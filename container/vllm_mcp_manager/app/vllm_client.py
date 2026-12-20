from .store import normalize_base_url


class VllmClient:
    def __init__(self, base_url, api_key=""):
        self.base_url = normalize_base_url(base_url)
        self.api_key = api_key

    def _headers(self):
        return {"Authorization": f"Bearer {self.api_key or 'EMPTY'}"}

    async def models(self):
        import httpx

        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                response = await client.get(f"{self.base_url}/models", headers=self._headers())
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(f"vLLM-Verbindung fehlgeschlagen: {str(exc)[:300]}") from exc
        models = payload.get("data", []) if isinstance(payload, dict) else []
        if not isinstance(models, list):
            raise RuntimeError("vLLM /models liefert keine Modellliste")
        return [model for model in models if isinstance(model, dict) and isinstance(model.get("id"), str)]

    async def chat(self, model, prompt, images=None, max_tokens=1200):
        import httpx

        if not model:
            raise ValueError("Zuerst ein Modell in der WebUI auswaehlen")
        content = [{"type": "text", "text": prompt}]
        content.extend({"type": "image_url", "image_url": {"url": image}} for image in (images or []))
        body = {
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": max_tokens,
            "temperature": 0.2,
        }
        try:
            timeout = httpx.Timeout(connect=8, read=240, write=30, pool=8)
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                response = await client.post(f"{self.base_url}/chat/completions", json=body, headers=self._headers())
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPStatusError as exc:
            message = exc.response.text[:700]
            raise RuntimeError(f"vLLM HTTP {exc.response.status_code}: {message}") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(f"vLLM-Anfrage fehlgeschlagen: {str(exc)[:300]}") from exc
        try:
            text = payload["choices"][0]["message"]["content"]
            usage = payload.get("usage") or {}
            tokens = int(usage.get("total_tokens") or 0)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise RuntimeError("vLLM-Antwort hat kein Chat-Ergebnis") from exc
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("vLLM hat keinen Text zurueckgegeben")
        return text.strip(), max(0, tokens)

