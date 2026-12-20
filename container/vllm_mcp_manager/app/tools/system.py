import json


async def run(name, client, model):
    models = await client.models()
    if name == "test_connection":
        return f"Verbindung OK: {len(models)} Modell(e) unter {client.base_url}", 0
    selected = next((entry for entry in models if entry["id"] == model), None)
    return json.dumps({
        "base_url": client.base_url,
        "selected_model": model or None,
        "model_available": selected is not None,
        "model_info": selected,
        "available_models": [entry["id"] for entry in models],
    }, ensure_ascii=False, indent=2), 0

