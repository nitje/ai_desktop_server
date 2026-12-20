PROMPTS = {
    "review_code": "Pruefe den folgenden Quellcode auf konkrete Fehler, Sicherheitsrisiken und sinnvolle Verbesserungen. Antworte auf Deutsch mit priorisierten Befunden. Fuehre den Code nicht aus. Sprache: {language}\n\n```\n{content}\n```",
    "analyze_error": "Analysiere diese Fehlermeldung auf Deutsch. Nenne wahrscheinlichste Ursachen, konkrete Pruefschritte und moegliche Korrekturen. Behaupte keine nicht belegten Fakten. Kontext: {language}\n\n```\n{content}\n```",
}


async def run(name, args, client, model):
    key = "code" if name == "review_code" else "error"
    content = str(args.get(key, "")).strip()
    if not content or len(content) > 50_000:
        raise ValueError(f"{key} fehlt oder ist laenger als 50.000 Zeichen")
    language = str(args.get("language" if name == "review_code" else "context", "")).strip()[:2000]
    prompt = PROMPTS[name].format(language=language or "nicht angegeben", content=content)
    return await client.chat(model, prompt, max_tokens=1600)

