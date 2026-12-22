#!/usr/bin/env python3
"""
Maakt hero.jpg-foto's met Imagen (Gemini API) voor recepten die er nog geen hebben.

Een recept krijgt een nieuwe foto als in public/<slug>/:
  - geen hero.jpg staat, of
  - een bestand `regenerate-hero` staat (wordt na afloop verwijderd).

Optioneel: zet een eigen Engelse prompt in public/<slug>/hero-prompt.txt.
Anders schrijft een Gemini-tekstmodel een fotoprompt op basis van de titel,
beschrijving en ingrediënten uit de JSON-LD.

Omgeving:
  GEMINI_API_KEY      verplicht
  IMAGEN_MODEL        optioneel; anders kiest het script het nieuwste beeldmodel van je sleutel
  GEMINI_TEXT_MODEL   standaard gemini-2.5-flash
  ONLY_SLUG           optioneel: alleen dit recept (forceert een nieuwe foto)
"""
import base64, io, json, os, pathlib, re, sys, urllib.request, urllib.error

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent / "public"
API = "https://generativelanguage.googleapis.com/v1beta/models"
KEY = os.environ.get("GEMINI_API_KEY", "").strip()
TEXT_MODEL = os.environ.get("GEMINI_TEXT_MODEL") or "gemini-2.5-flash"
ONLY = (os.environ.get("ONLY_SLUG") or "").strip().strip("/")
SIZE = (900, 672)  # zelfde formaat als de bestaande foto's

STYLE = (
    "Professional overhead food photography, the finished dish served in a ceramic bowl or plate "
    "on a rustic wooden table, soft natural window light, shallow depth of field, appetizing, "
    "realistic textures, no text, no hands, no people."
)


def list_models():
    models, token = [], ""
    while True:
        url = f"{API}?pageSize=1000" + (f"&pageToken={token}" if token else "")
        req = urllib.request.Request(url, headers={"x-goog-api-key": KEY})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
        models += data.get("models", [])
        token = data.get("nextPageToken")
        if not token:
            return models


def version_key(name):
    return [int(n) for n in re.findall(r"\d+", name)]


def pick_image_model():
    """Geeft (model, methode). IMAGEN_MODEL wint; anders het nieuwste beschikbare beeldmodel."""
    models = list_models()
    image = [m for m in models if "imag" in m["name"]]
    print("Beschikbare beeldmodellen: " + ", ".join(
        f'{m["name"].split("/")[-1]} ({"/".join(m.get("supportedGenerationMethods", []))})' for m in image))
    if os.environ.get("IMAGEN_MODEL"):
        want = os.environ["IMAGEN_MODEL"]
        m = next((m for m in models if m["name"].endswith("/" + want)), None)
        methods = m.get("supportedGenerationMethods", []) if m else []
        return want, "predict" if "predict" in methods or "imagen" in want else "generateContent"
    imagen = [m["name"].split("/")[-1] for m in image
              if m["name"].split("/")[-1].startswith("imagen") and "predict" in m.get("supportedGenerationMethods", [])]
    # standaardvariant boven fast/ultra, en de nieuwste versie eerst
    imagen.sort(key=lambda n: ("fast" not in n and "ultra" not in n, version_key(n)), reverse=True)
    if imagen:
        return imagen[0], "predict"
    gem = [m["name"].split("/")[-1] for m in image
           if m["name"].split("/")[-1].startswith("gemini")
           and "generateContent" in m.get("supportedGenerationMethods", [])]
    gem.sort(key=lambda n: ("preview" not in n, version_key(n)), reverse=True)
    if gem:
        return gem[0], "generateContent"
    raise RuntimeError("geen beeldmodel beschikbaar voor deze sleutel")


def post(model, method, body):
    req = urllib.request.Request(
        f"{API}/{model}:{method}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": KEY},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{model}:{method} gaf HTTP {e.code}: {e.read()[:300]!r}") from None


def recipe_data(page):
    m = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)
    return json.loads(m.group(1)) if m else {}


def make_prompt(folder, data):
    own = folder / "hero-prompt.txt"
    if own.exists() and own.read_text().strip():
        return own.read_text().strip()
    name = data.get("name", folder.name)
    desc = data.get("description", "")
    ingr = ", ".join(data.get("recipeIngredient", [])[:12])
    fallback = f"{name}. {desc} {STYLE}"
    try:
        res = post(TEXT_MODEL, "generateContent", {
            "contents": [{"parts": [{"text": (
                "Write one English image-generation prompt (max 70 words) for a photo of this "
                "finished dish. Describe only what is visible on the plate. Reply with the prompt only.\n\n"
                f"Recipe (Dutch): {name}\nDescription: {desc}\nIngredients: {ingr}"
            )}]}],
        })
        text = res["candidates"][0]["content"]["parts"][0]["text"].strip()
        return f"{text} {STYLE}"
    except Exception as e:  # tekstmodel is een extraatje; zonder gaat het ook
        print(f"  ! prompt via {TEXT_MODEL} mislukt ({e}); gebruik titel + beschrijving")
        return fallback


def render(model, method, prompt):
    if method == "predict":
        res = post(model, "predict", {
            "instances": [{"prompt": prompt}],
            "parameters": {"sampleCount": 1, "aspectRatio": "4:3", "personGeneration": "dont_allow"},
        })
        preds = res.get("predictions") or []
        if preds and "bytesBase64Encoded" in preds[0]:
            return base64.b64decode(preds[0]["bytesBase64Encoded"])
        raise RuntimeError(f"geen afbeelding terug: {json.dumps(res)[:300]}")
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "4:3"}},
    }
    try:
        res = post(model, "generateContent", body)
    except RuntimeError as e:
        if "HTTP 400" not in str(e):
            raise
        body["generationConfig"] = {"responseModalities": ["TEXT", "IMAGE"]}
        res = post(model, "generateContent", body)
    for part in res.get("candidates", [{}])[0].get("content", {}).get("parts", []):
        inline = part.get("inlineData") or part.get("inline_data")
        if inline and inline.get("data"):
            return base64.b64decode(inline["data"])
    raise RuntimeError(f"geen afbeelding terug: {json.dumps(res)[:300]}")


def generate(folder, model, method):
    page = (folder / "index.html").read_text()
    data = recipe_data(page)
    prompt = make_prompt(folder, data)
    print(f"  prompt: {prompt}")
    img = Image.open(io.BytesIO(render(model, method, prompt))).convert("RGB")
    # bijsnijden naar 900x672 (4:3) en verkleinen
    w, h = img.size
    target = SIZE[0] / SIZE[1]
    if w / h > target:
        nw = int(h * target); img = img.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    else:
        nh = int(w / target); img = img.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    img.resize(SIZE, Image.LANCZOS).save(folder / "hero.jpg", quality=85)
    marker = folder / "regenerate-hero"
    if marker.exists():
        marker.unlink()


def main():
    if not KEY:
        print("::warning::GEMINI_API_KEY ontbreekt; geen foto's gemaakt. "
              "Zet hem bij Settings → Secrets and variables → Actions.")
        return 0
    if ONLY:
        todo = [ROOT / ONLY]
        if not (todo[0] / "index.html").exists():
            print(f"::error::Recept '{ONLY}' niet gevonden in public/")
            return 1
    else:
        todo = [
            d for d in sorted(ROOT.iterdir())
            if (d / "index.html").exists() and d.name != "toevoegen"
            and (not (d / "hero.jpg").exists() or (d / "regenerate-hero").exists())
        ]
    if not todo:
        print("Alle recepten hebben al een foto.")
        return 0
    model, method = pick_image_model()
    print(f"Beeldmodel: {model} ({method})")
    failed = 0
    for folder in todo:
        print(f"→ {folder.name}")
        try:
            generate(folder, model, method)
            print("  ✓ hero.jpg gemaakt")
        except Exception as e:
            failed += 1
            print(f"::error::{folder.name}: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
