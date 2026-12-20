import base64
import binascii
import io

from PIL import Image, ImageOps, UnidentifiedImageError


MAX_IMAGE_BYTES = 1_300_000
MAX_IMAGE_PIXELS = 20_000_000
MAX_SIDE = 1600

PROMPTS = {
    "analyze_image": "Beschreibe dieses Bild detailliert auf Deutsch. Trenne direkt Sichtbares von Vermutungen.",
    "compare_images": "Vergleiche Bild 1 und Bild 2 auf Deutsch. Nenne konkrete sichtbare Unterschiede und priorisierte Verbesserungsvorschlaege.",
    "analyze_ui": "Analysiere diesen UI-Screenshot auf Deutsch: Layout, Farben, Abstaende, Hierarchie, Lesbarkeit und auffaellige Probleme. Behaupte keine unsichtbaren DOM-Eigenschaften.",
    "extract_text": "Lies den sichtbaren Text im Bild moeglichst wortgetreu und in Lesereihenfolge. Markiere unsichere Stellen, statt sie zu erfinden.",
    "identify_components": "Liste sichtbare UI-Komponenten auf Deutsch: Buttons, Menues, Eingaben, Navigation, Tabellen, Dialoge und Statusanzeigen. Beschreibe jeweils Position und Beschriftung.",
    "ask_vision": "Beantworte die Frage anhand des Bildes auf Deutsch. Sage klar, wenn etwas nicht erkennbar ist. Frage: {question}",
    "suggest_css": "Schlage konkretes CSS fuer das sichtbare UI auf Deutsch vor. Nenne Selektoren nur als Vorschlag, da der echte DOM nicht vorliegt. Ziel: {goal}",
    "compare_ui": "Vergleiche Bild 1 (Referenz) mit Bild 2 (Nachbau) auf Deutsch. Priorisiere die groessten sichtbaren Abweichungen bei Layout, Typografie, Farbe und Abstand.",
    "check_accessibility": "Pruefe nur visuell erkennbare Barrieren im Screenshot: Kontrast, Textgroesse, Fokus-Hinweise und erkennbare Bedienelemente. ARIA, Tastaturbedienung und DOM-Semantik sind aus einem Bild nicht pruefbar.",
}


def prepare_image(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Bild als base64 oder data:image/...;base64,... angeben")
    source = value.strip()
    if source.startswith("data:"):
        header, separator, source = source.partition(",")
        if not separator or ";base64" not in header.lower() or not header.lower().startswith("data:image/"):
            raise ValueError("Nur base64-kodierte Bild-Daten-URIs sind erlaubt")
    if len(source) > MAX_IMAGE_BYTES * 4 // 3 + 16:
        raise ValueError("Bild zu gross; maximal 1,3 MB pro Bild")
    try:
        raw = base64.b64decode(source, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Bild ist kein gueltiges base64") from exc
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("Bild zu gross oder leer; maximal 1,3 MB")
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            if opened.format not in ("PNG", "JPEG", "WEBP"):
                raise ValueError("Nur PNG, JPEG oder WebP erlaubt")
            if opened.width * opened.height > MAX_IMAGE_PIXELS:
                raise ValueError("Bildaufloesung zu hoch")
            image = ImageOps.exif_transpose(opened)
            image.load()
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            if image.mode != "RGB":
                background = Image.new("RGBA", image.size, "white")
                background.alpha_composite(image.convert("RGBA"))
                image = background.convert("RGB")
            output = io.BytesIO()
            if opened.format == "PNG":
                image.save(output, format="PNG", optimize=True)
                if output.tell() <= MAX_IMAGE_BYTES:
                    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")
                output = io.BytesIO()
            image.save(output, format="JPEG", quality=88, optimize=True)
            encoded = output.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError("Bilddatei konnte nicht gelesen werden") from exc
    if len(encoded) > MAX_IMAGE_BYTES:
        raise ValueError("Bild nach Verarbeitung noch zu gross")
    return "data:image/jpeg;base64," + base64.b64encode(encoded).decode("ascii")


async def run(name, args, client, model):
    prompt = PROMPTS[name]
    if name == "ask_vision":
        question = str(args.get("question", "")).strip()
        if not question or len(question) > 4000:
            raise ValueError("Frage fehlt oder ist zu lang")
        prompt = prompt.format(question=question)
    elif name == "suggest_css":
        prompt = prompt.format(goal=str(args.get("goal", "")).strip()[:2000] or "sichtbares Layout verbessern")
    if name in ("compare_images", "compare_ui"):
        keys = ("first_image", "second_image") if name == "compare_images" else ("reference_image", "implementation_image")
        images = [prepare_image(args.get(key)) for key in keys]
    else:
        images = [prepare_image(args.get("image"))]
    return await client.chat(model, prompt, images)

