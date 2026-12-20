# ai_desktop_server v0.62
ai_desktop_server with vllm-webgui(docker) | LM Studio | VS Code | ComfyUI | OpenWebui | Ollama | unsloth | vllm mcp manager | huggingface mirror ... RTX 6000 Pro Workstation optimized
<br><br><br>
Vorraussetzung:<br>
Debian 13.5/13.8 mit Desktop gnome ist Vorinstalliert
<br><br>
Video zum Setup: https://youtu.be/MUCXDlkUb0w
<br>
Video zum Setup in Visual Studio Code: https://youtu.be/IvAOa-rEq-c
<br>
Video zu Updates: https://youtu.be/eXfz6yDgprE
<br><br><br>
Im Persöhnlichen Ordner wird auch ein link zu ComfyUI erstellt wo ihr Model und output findet.
<br><br><br>
GGUF option hinzugefügt ist aber in BETA
<br>
# Update/Aktualisieren:
Alle Dateien überschreiben und beim ausführen die auswahl "Reparieren/aktualisieren" nutzen.
# Das Script "ai_desktop_server_vllm.sh" wird nicht mehr genutzt.
# Es ist auf meine Hardware angepasst RTX6000Pro mit Mainboard(ASUS ROG Strix Z590-E Gaming WiFi) und Netzteil(Corsair HX1500i), gebt die Dateien euren AI-Agent um es auf eure Hardware anzupassen oder Fehler die unweiglich entstehen durch Betriebsystem oder App Updates zu korrigieren.
<br>
<br>
<br>
vLLM Zusatzargumente:
<br>
# OpenAI/GPT-OSS-120B #
<br>

--gpu-memory-utilization 0.88 --max-model-len 131072 --max-num-seqs 1 --max-num-batched-tokens 8192 --enable-auto-tool-choice --tool-call-parser openai
<br>
# Qwen/Qwen3-Coder-Next-FP8 #
<br>

--gpu-memory-utilization 0.88 --max-model-len 131072 --max-num-seqs 1 --max-num-batched-tokens 8192 --enable-auto-tool-choice --tool-call-parser qwen3_coder
<br>
# meta-models/Muse-Glimmer-1.5-30B-NVFP4 #
<br>
ACHTUNG DOCKER IMAGE == vllm/vllm-openai:muse-glimmer-15
<br><br>
--gpu-memory-utilization 0.55 --max-model-len auto --max-num-seqs 2 --max-num-batched-tokens 8192 --trust-remote-code --enable-prefix-caching --enable-auto-tool-choice --tool-call-parser muse --reasoning-parser muse --generation-config auto --speculative-config '{"method":"dflash","model":"meta-models/Muse-Glimmer-1.5-30B-NVFP4-assistant","num_speculative_tokens":15}' --kv-cache-dtype nvfp4_swa_fp8
<br><br><br><br>
# optional:

--max-num-seqs 2

--enable-reasoning

--reasoning-parser qwen3

--enable-force-include-usage

--kv-cache-dtype fp8

--kv-cache-dtype fp8_e4m3
<br><br><br>
# Aktualisierungen in v0.62 (nur ein Versionssprung)<br>
- Lüftersteuerung<br><br>
- CONTAINER: vllm MCP Manager - am besten hinter NPM mit gültigen Zertifikat als Beispiel verlangt "Craft Anything" https<br><br>
- CONTAINER: Hugging Face Mirror - am besten hinter NPM mit gültigen Zertifikat dann muss kein Pfad angegeben werden<br><br>
- Mit HOTFIX: 2026-12-04-hwmon-psu-filter
<br><br><br>

# Bilder:
<br>
ComfyUi:
<img src="https://interceptor.marconitschke.de/attachment.php?aid=824" alt="ai_desktop_server_rtx6000pro_workstation_comfyui">
<br><br><br>
GGUF integration:
<img src="https://interceptor.marconitschke.de/attachment.php?aid=827" alt="ai_desktop_server_rtx6000pro_workstation_gguf">
<br><br>
GGUF integration mit Link:
<img src="https://interceptor.marconitschke.de/attachment.php?aid=828" alt="ai_desktop_server_rtx6000pro_workstation_gguf_link">
<br><br>
Kodierung mit VS-Code-1:
<img src="https://interceptor.marconitschke.de/attachment.php?aid=829" alt="ai_desktop_server_rtx6000pro_workstation_120b_tetris">
<br><br>
Kodierung mit VS-Code-2:
<img src="https://interceptor.marconitschke.de/attachment.php?aid=830" alt="ai_desktop_server_rtx6000pro_workstation_qwen3_coder_next_tetris">
<br><br>
Startzeit:
<img src="https://interceptor.marconitschke.de/attachment.php?aid=831" alt="ai_desktop_server_rtx6000pro_workstation_timer_indicator">
<br><br>
Sytemauslastung & Settings:
<img src="https://interceptor.marconitschke.de/attachment.php?aid=833" alt="ai_desktop_server_rtx6000pro_workstation_display_system_load">
<br>
Oberfläche erweitert:
<img src="https://interceptor.marconitschke.de/attachment.php?aid=872" alt="ai_desktop_server_rtx6000pro_workstation_new">
<br>
<img src="https://interceptor.marconitschke.de/attachment.php?aid=873" alt="ai_desktop_server_rtx6000pro_workstation_mcp">
<br>
