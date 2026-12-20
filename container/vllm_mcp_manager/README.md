# vLLM MCP Manager

Eigenstaendiger CPU-Container mit WebUI und MCP Streamable HTTP. Der vorhandene
vLLM-Container wird nicht veraendert. Bildwerkzeuge brauchen ein vLLM-Modell,
das Bild-Eingaben ueber `/v1/chat/completions` unterstuetzt.

## Manuell starten

1. In `.env` `MCP_MANAGER_TOKEN` auf einen zufaelligen Wert setzen:
   `python3 -c 'import secrets; print(secrets.token_hex(32))'`
2. `MCP_PORT`, `VLLM_BASE_URL` und `MCP_ALLOWED_HOSTS` pruefen. Bei einem
   anderen LAN-Namen/IP oder Port den entsprechenden `Host:Port`-Eintrag in
   `MCP_ALLOWED_HOSTS` ergaenzen. Hinter einem Reverse Proxy auch den Hostnamen
   der oeffentlichen MCP-URL aufnehmen, z. B. `mcp.example.org` ohne Port bei
   HTTPS auf 443. Entscheidend ist der weitergeleitete HTTP-Host-Header, nicht
   die IP des Proxys. Der Beispielwert `192.168.10.99` ist nicht automatisch
   die aktuelle Serveradresse.
3. Im Ordner `container/vllm_mcp_manager` ausfuehren:
   `docker compose -f compose.yml up -d --build`
4. WebUI: `http://SERVER-IP:16000/`. Mit dem Token aus `.env` anmelden,
   Verbindung testen, Modell auswaehlen und speichern.
5. MCP-Endpunkt: `http://SERVER-IP:16000/mcp`. Im MCP-Client den Header
   `Authorization: Bearer DEIN_TOKEN` setzen. Der genaue Eintrag ist vom
   jeweiligen MCP-Client abhaengig.

Auf Debian erreicht der Container den vLLM-Dienst auf demselben Host ueber
`host.docker.internal`; Compose setzt dafuer `host-gateway`. Alternativ kann
in der WebUI oder `.env` eine LAN-IP oder externe vLLM-URL verwendet werden.
Beim ersten Start setzt `VLLM_BASE_URL` die Adresse; nach dem Speichern in der
WebUI hat `data/config.json` Vorrang. Die `.env` wird nicht ins Image kopiert.
`data/config.json`, `data/stats.json`
und `data/logs/` bleiben auf dem Host erhalten.

## Werkzeuge

Vision: `analyze_image`, `compare_images`, `analyze_ui`, `extract_text`,
`identify_components`, `ask_vision`, `suggest_css`, `compare_ui`,
`check_accessibility`.

Code: `review_code`, `analyze_error`.

System: `get_model_info`, `test_connection`.

Bilder werden als base64 oder `data:image/...;base64,...` uebergeben.
Zulaessig sind PNG, JPEG und WebP bis 1,3 MB je Bild. Die WebUI verkleinert
hochgeladene Bilder vor dem Versand. Die Bildanalyse und Texterkennung sind
Modellausgaben, kein exakter OCR- oder Pixelvergleich. Eine visuelle
Accessibility-Pruefung kann keine DOM-, ARIA- oder Tastaturpruefung ersetzen.
Deaktivierte Werkzeuge bleiben im MCP-Katalog sichtbar, lehnen Aufrufe aber ab.

Der Dienst ist fuer ein vertrauenswuerdiges LAN gedacht. Ohne TLS ist das
Bearer-Token im Netzwerkverkehr nicht verschluesselt; fuer fremde Netze einen
TLS-Reverse-Proxy und eine Firewall verwenden. `.env` nicht veroeffentlichen.

## Betrieb

- Status: `docker compose -f compose.yml ps`
- Logs: `docker compose -f compose.yml logs -f --tail=100`
- Stop: `docker compose -f compose.yml down`
- Update: `docker compose -f compose.yml up -d --build`

## Craft Anything nach einem Update

Craft behandelt diesen MCP-Server als externes Plugin. Die Plugin-ID `vision`
ergibt Toolnamen wie `vision_analyze_image` und `vision_compare_images`.
Eine Antwort des Modells ueber angeblich fehlende Tools ist kein zuverlaessiger
Test fuer den MCP-Katalog.

1. In Craft unter Settings -> Plugins pruefen, ob `vision` aktiviert ist, die
   HTTPS-URL auf `/mcp` endet und der Header `Authorization: Bearer <Token>`
   noch vorhanden ist. Das Token nicht in Logs oder Screenshots weitergeben.
2. `craft-anything-cli plugins-list` ausfuehren. Die Liste muss die gecachten
   `vision_`-Tools enthalten. Wenn nicht: in Craft das Plugin aktualisieren
   oder `craft-anything-cli plugins-refresh --id vision --allow-run` ausfuehren.
   Danach Craft neu starten und eine neue Sitzung beginnen.
3. Wenn Craft als MCP-Server fuer einen anderen Agenten genutzt wird, dort das
   Toolset `vision` mit `enable_toolset` aktivieren. In Craft selbst muss die
   neue Sitzung die aktualisierte Plugin-Liste laden.
4. Falls die Aktualisierung `401` meldet, Token/Header pruefen. Bei `421`
   den oeffentlichen Hostnamen in `MCP_ALLOWED_HOSTS` aufnehmen. Wenn die Tools
   sichtbar sind, aber Bildaufrufe scheitern, das ausgewaehlte vLLM-Modell
   auf Bild-Eingaben pruefen.

