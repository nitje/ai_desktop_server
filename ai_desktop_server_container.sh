#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

ROOT_PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export PATH="${ROOT_PATH}:${PATH:-}"

DEFAULT_APP_NAME="ai_desktop_server"
APP_NAME="${APP_NAME:-${DEFAULT_APP_NAME}}"
AI_BASE_DIR="${AI_BASE_DIR:-/opt/${APP_NAME}}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_CONTAINER_DIR="${SOURCE_CONTAINER_DIR:-${SCRIPT_DIR}/container}"
TARGET_CONTAINER_DIR="${TARGET_CONTAINER_DIR:-${AI_BASE_DIR}/container}"

OPEN_WEBUI_DEFAULT_PORT="${OPEN_WEBUI_DEFAULT_PORT:-28080}"
OPEN_WEBUI_DEFAULT_IMAGE="${OPEN_WEBUI_DEFAULT_IMAGE:-ghcr.io/open-webui/open-webui:main}"
OPEN_WEBUI_OLLAMA_DEFAULT_IMAGE="${OPEN_WEBUI_OLLAMA_DEFAULT_IMAGE:-ghcr.io/open-webui/open-webui:ollama}"
OLLAMA_DEFAULT_IMAGE="${OLLAMA_DEFAULT_IMAGE:-ollama/ollama:0.9.3}"
OLLAMA_DEFAULT_PORT="${OLLAMA_DEFAULT_PORT:-11434}"
UNSLOTH_DEFAULT_IMAGE="${UNSLOTH_DEFAULT_IMAGE:-unsloth/unsloth}"
UNSLOTH_DEFAULT_STUDIO_PORT="${UNSLOTH_DEFAULT_STUDIO_PORT:-38000}"
UNSLOTH_DEFAULT_JUPYTER_PORT="${UNSLOTH_DEFAULT_JUPYTER_PORT:-38888}"
UNSLOTH_DEFAULT_SSH_PORT="${UNSLOTH_DEFAULT_SSH_PORT:-2222}"
UNSLOTH_DEFAULT_SHM_SIZE="${UNSLOTH_DEFAULT_SHM_SIZE:-16g}"
UNSLOTH_DEFAULT_PASSWORD="${UNSLOTH_DEFAULT_PASSWORD:-changeme}"
DEFAULT_RESTART_POLICY="${DEFAULT_RESTART_POLICY:-unless-stopped}"
PROJECTS=(open_webui open_webui_ollama unsloth)

if [[ "${EUID}" -eq 0 ]]; then
  SUDO=""
else
  SUDO="sudo"
fi

need_sudo() {
  if [[ -n "${SUDO}" ]]; then
    if ! command -v sudo >/dev/null 2>&1; then
      echo "sudo ist nicht installiert. Bitte als root starten:"
      echo "  su -"
      echo "  cd /pfad/zum/script"
      echo "  bash ./ai_desktop_server_container.sh"
      exit 1
    fi
    if ! sudo -v; then
      echo "Keine sudo-Rechte. Bitte als root starten."
      exit 1
    fi
  fi
}

run_root() {
  need_sudo
  if [[ -n "${SUDO}" ]]; then
    sudo "$@"
  else
    "$@"
  fi
}

section() {
  echo
  echo "============================================================"
  echo "$1"
  echo "============================================================"
}

ask_yes_no() {
  local prompt="$1"
  local default="${2:-n}"
  local suffix="[y/N]"
  local answer
  if [[ "${default}" == "y" ]]; then
    suffix="[Y/n]"
  fi
  while true; do
    read -r -p "${prompt} ${suffix} " answer
    answer="${answer:-${default}}"
    case "${answer,,}" in
      y|yes|j|ja) return 0 ;;
      n|no|nein) return 1 ;;
      *) echo "Bitte mit y/n antworten." ;;
    esac
  done
}

ask_value() {
  local prompt="$1"
  local default="$2"
  local value
  read -r -p "${prompt} [${default}]: " value
  echo "${value:-${default}}"
}

ask_optional_value() {
  local prompt="$1"
  local default="${2:-}"
  local value
  if [[ -n "${default}" ]]; then
    read -r -p "${prompt} [${default}]: " value
    echo "${value:-${default}}"
  else
    read -r -p "${prompt} [leer = nicht setzen]: " value
    echo "${value}"
  fi
}

ask_port() {
  local prompt="$1"
  local default="$2"
  local value
  while true; do
    value="$(ask_value "${prompt}" "${default}")"
    if [[ "${value}" =~ ^[0-9]+$ ]] && (( value >= 1 && value <= 65535 )); then
      echo "${value}"
      return 0
    fi
    echo "Bitte einen Port von 1 bis 65535 eingeben."
  done
}

ask_restart_policy() {
  local default="$1"
  local value
  echo "Restart Policy: no, unless-stopped, always, on-failure" >&2
  while true; do
    value="$(ask_value "restart" "${default}")"
    case "${value}" in
      no|unless-stopped|always|on-failure) echo "${value}"; return 0 ;;
      *) echo "Bitte no, unless-stopped, always oder on-failure eingeben." >&2 ;;
    esac
  done
}

ask_unsloth_gpu_profile() {
  local choice
  echo "Unsloth GPU/Runtime Profil:" >&2
  echo "1) NVIDIA CUDA (aktuell empfohlen fuer dieses System)" >&2
  echo "2) NVIDIA CUDA Multi-GPU (alle GPUs an Docker durchreichen)" >&2
  echo "3) AMD ROCm vorbereiten (/dev/kfd + /dev/dri)" >&2
  echo "4) Vulkan/GGUF/CPU ohne NVIDIA-Runtime" >&2
  while true; do
    read -r -p "Unsloth Profil Auswahl [1]: " choice
    choice="${choice:-1}"
    case "${choice}" in
      1) echo "nvidia"; return 0 ;;
      2) echo "nvidia-multi"; return 0 ;;
      3) echo "amd-rocm"; return 0 ;;
      4) echo "cpu-vulkan"; return 0 ;;
      *) echo "Bitte 1, 2, 3 oder 4 eingeben." >&2 ;;
    esac
  done
}

command_ok() {
  command -v "$1" >/dev/null 2>&1
}

compose_cmd() {
  if command_ok docker && docker compose version >/dev/null 2>&1; then
    echo "docker compose"
    return 0
  fi
  if command_ok docker-compose; then
    echo "docker-compose"
    return 0
  fi
  return 1
}

compose_file_source() {
  local project="$1"
  if [[ -f "${SOURCE_CONTAINER_DIR}/${project}/docker-compose.yml" ]]; then
    echo "${SOURCE_CONTAINER_DIR}/${project}/docker-compose.yml"
  elif [[ -f "${SOURCE_CONTAINER_DIR}/${project}/docker-compose.yaml" ]]; then
    echo "${SOURCE_CONTAINER_DIR}/${project}/docker-compose.yaml"
  else
    return 1
  fi
}

project_dir() {
  echo "${TARGET_CONTAINER_DIR}/$1"
}

project_compose_file() {
  echo "$(project_dir "$1")/docker-compose.yml"
}

project_installed() {
  [[ -f "$(project_compose_file "$1")" ]]
}

primary_lan_ip() {
  hostname -I 2>/dev/null | awk '{print $1}'
}

port_in_use() {
  local port="$1"
  if command_ok ss; then
    ss -ltnH 2>/dev/null | awk '{print $4}' | grep -Eq "[:.]${port}$"
    return $?
  fi
  return 1
}

warn_port_if_used() {
  local port="$1"
  if port_in_use "${port}"; then
    echo "Port ${port} scheint bereits belegt zu sein."
    ask_yes_no "Trotzdem fortsetzen?" "n"
  fi
}

installed_port_for() {
  local project="$1"
  local container_port="$2"
  local fallback="$3"
  local file
  file="$(project_compose_file "${project}")"
  if [[ -f "${file}" ]]; then
    local port
    port="$(grep -E "^[[:space:]]+- \"[0-9]+:${container_port}\"" "${file}" | head -n1 | sed -E "s/.*\"([0-9]+):${container_port}\".*/\1/" || true)"
    if [[ -n "${port}" ]]; then
      echo "${port}"
      return 0
    fi
  fi
  echo "${fallback}"
}

docker_status() {
  local project="$1"
  if ! command_ok docker; then
    echo "Docker fehlt"
    return
  fi
  local count names
  names="$(docker ps --filter "label=com.docker.compose.project=${project}" --format '{{.Names}}' 2>/dev/null || true)"
  count="$(printf "%s\n" "${names}" | sed '/^$/d' | wc -l | tr -d ' ')"
  if [[ "${count}" != "0" ]]; then
    echo "running (${count})"
    return
  fi
  names="$(docker ps -a --filter "label=com.docker.compose.project=${project}" --format '{{.Names}}' 2>/dev/null || true)"
  count="$(printf "%s\n" "${names}" | sed '/^$/d' | wc -l | tr -d ' ')"
  if [[ "${count}" != "0" ]]; then
    echo "stopped (${count})"
    return
  fi
  echo "fehlt"
}

scan_status() {
  section "Container / Docker Compose Status"
  printf "%-28s %s\n" "Docker" "$(command_ok docker && echo installiert || echo fehlt)"
  printf "%-28s %s\n" "Docker Compose" "$(compose_cmd >/dev/null 2>&1 && echo installiert || echo fehlt)"
  echo
  printf "%-28s %-16s %-18s %s\n" "Projekt" "Quelle" "Installation" "Container"
  for project in "${PROJECTS[@]}"; do
    local source_state="fehlt"
    local install_state="fehlt"
    compose_file_source "${project}" >/dev/null 2>&1 && source_state="vorhanden"
    project_installed "${project}" && install_state="vorhanden"
    printf "%-28s %-16s %-18s %s\n" "${project}" "${source_state}" "${install_state}" "$(docker_status "${project}")"
  done
  echo
  echo "Quelle: ${SOURCE_CONTAINER_DIR}"
  echo "Ziel:   ${TARGET_CONTAINER_DIR}"
}

choose_action() {
  local project="$1"
  local action
  if project_installed "${project}"; then
    echo "Optionen fuer ${project}:" >&2
    echo "r) reparieren/aktualisieren" >&2
    echo "u) deinstallieren" >&2
    echo "s) ueberspringen" >&2
    while true; do
      read -r -p "Auswahl [s]: " action
      case "${action,,}" in
        r|repair|reparieren) echo "repair"; return 0 ;;
        u|uninstall|deinstallieren) echo "uninstall"; return 0 ;;
        ""|s|skip) echo "skip"; return 0 ;;
        *) echo "Bitte r, u oder s eingeben." >&2 ;;
      esac
    done
  else
    echo "Optionen fuer ${project}:" >&2
    echo "i) installieren" >&2
    echo "s) ueberspringen" >&2
    while true; do
      read -r -p "Auswahl [s]: " action
      case "${action,,}" in
        i|install|installieren) echo "install"; return 0 ;;
        ""|s|skip) echo "skip"; return 0 ;;
        *) echo "Bitte i oder s eingeben." >&2 ;;
      esac
    done
  fi
}

ensure_dependencies() {
  if ! command_ok docker; then
    echo "Docker fehlt. Bitte zuerst Docker mit ai_desktop_server.sh installieren."
    return 1
  fi
  if ! compose_cmd >/dev/null 2>&1; then
    echo "Docker Compose fehlt. Bitte zuerst docker-compose-plugin oder docker-compose installieren."
    return 1
  fi
}

compose_down() {
  local project="$1"
  local remove_volumes="${2:-n}"
  local file
  file="$(project_compose_file "${project}")"
  if [[ ! -f "${file}" ]]; then
    return 0
  fi
  local cmd
  cmd="$(compose_cmd)"
  if [[ "${cmd}" == "docker compose" ]]; then
    if [[ "${remove_volumes}" == "y" ]]; then
      run_root docker compose -f "${file}" -p "${project}" down --remove-orphans -v
    else
      run_root docker compose -f "${file}" -p "${project}" down --remove-orphans
    fi
  else
    if [[ "${remove_volumes}" == "y" ]]; then
      run_root docker-compose -f "${file}" -p "${project}" down --remove-orphans -v
    else
      run_root docker-compose -f "${file}" -p "${project}" down --remove-orphans
    fi
  fi
}

compose_up() {
  local project="$1"
  local file
  file="$(project_compose_file "${project}")"
  local cmd
  cmd="$(compose_cmd)"
  if [[ "${cmd}" == "docker compose" ]]; then
    run_root docker compose -f "${file}" -p "${project}" pull
    run_root docker compose -f "${file}" -p "${project}" up -d --force-recreate
  else
    run_root docker-compose -f "${file}" -p "${project}" pull
    run_root docker-compose -f "${file}" -p "${project}" up -d --force-recreate
  fi
}

install_compose_file() {
  local project="$1"
  local tmp="$2"
  local target_dir
  target_dir="$(project_dir "${project}")"
  run_root install -d -m 0755 "${target_dir}"
  run_root install -m 0644 "${tmp}" "$(project_compose_file "${project}")"
}

write_limit_lines() {
  local mem_limit="$1"
  local cpus="$2"
  if [[ -n "${mem_limit}" ]]; then
    echo "    mem_limit: \"${mem_limit}\""
  fi
  if [[ -n "${cpus}" ]]; then
    echo "    cpus: \"${cpus}\""
  fi
}

generate_open_webui_compose() {
  local tmp="$1"
  local port="$2"
  local image="$3"
  local restart="$4"
  local mem_limit="$5"
  local cpus="$6"
  {
    echo "# Generated by ai_desktop_server_container.sh"
    echo "services:"
    echo "  open_webui:"
    echo "    image: \"${image}\""
    echo "    container_name: open_webui"
    echo "    restart: \"${restart}\""
    write_limit_lines "${mem_limit}" "${cpus}"
    echo "    ports:"
    echo "      - \"${port}:8080\""
    echo "    volumes:"
    echo "      - ./data:/app/backend/data"
    echo "    network_mode: bridge"
  } >"${tmp}"
}

generate_open_webui_ollama_compose() {
  local tmp="$1"
  local web_port="$2"
  local ollama_port="$3"
  local web_image="$4"
  local ollama_image="$5"
  local restart="$6"
  local web_mem="$7"
  local web_cpus="$8"
  local ollama_mem="$9"
  local ollama_cpus="${10}"
  {
    echo "# Generated by ai_desktop_server_container.sh"
    echo "services:"
    echo "  open_webui_ollama:"
    echo "    image: \"${web_image}\""
    echo "    container_name: open_webui_ollama"
    echo "    restart: \"${restart}\""
    write_limit_lines "${web_mem}" "${web_cpus}"
    echo "    ports:"
    echo "      - \"${web_port}:8080\""
    echo "    volumes:"
    echo "      - ./data:/app/backend/data"
    echo "      - ./ollama:/root/.ollama"
    echo "    environment:"
    echo "      - OLLAMA_BASE_URL=http://ollama:11434"
    echo "    depends_on:"
    echo "      - ollama"
    echo "    networks:"
    echo "      - net"
    echo
    echo "  ollama:"
    echo "    image: \"${ollama_image}\""
    echo "    container_name: ollama"
    echo "    restart: \"${restart}\""
    write_limit_lines "${ollama_mem}" "${ollama_cpus}"
    echo "    ports:"
    echo "      - \"${ollama_port}:11434\""
    echo "    volumes:"
    echo "      - ./ollama:/root/.ollama"
    echo "    networks:"
    echo "      - net"
    echo "    deploy:"
    echo "      resources:"
    echo "        reservations:"
    echo "          devices:"
    echo "            - capabilities: [gpu]"
    echo
    echo "networks:"
    echo "  net:"
    echo "    driver: bridge"
  } >"${tmp}"
}

write_unsloth_gpu_lines() {
  local profile="$1"
  case "${profile}" in
    nvidia|nvidia-multi)
      echo "    deploy:"
      echo "      resources:"
      echo "        reservations:"
      echo "          devices:"
      echo "            - driver: nvidia"
      echo "              count: all"
      echo "              capabilities: [gpu]"
      ;;
    amd-rocm)
      echo "    devices:"
      echo "      - /dev/kfd:/dev/kfd"
      echo "      - /dev/dri:/dev/dri"
      echo "    group_add:"
      echo "      - video"
      echo "      - render"
      echo "    security_opt:"
      echo "      - seccomp=unconfined"
      ;;
    cpu-vulkan)
      echo "    # CPU/GGUF/Vulkan Profil: bei Bedarf /dev/dri manuell als device einbinden."
      ;;
  esac
}

generate_unsloth_compose() {
  local tmp="$1"
  local studio_port="$2"
  local jupyter_port="$3"
  local ssh_port="$4"
  local image="$5"
  local restart="$6"
  local mem_limit="$7"
  local cpus="$8"
  local shm_size="$9"
  local password="${10}"
  local profile="${11}"
  local work_dir="${12}"
  local datasets_dir="${13}"
  local outputs_dir="${14}"
  local models_dir="${15}"
  local hf_cache_dir="${16}"
  local gguf_dir="${17}"
  local comfy_models_dir="${18}"
  {
    echo "# Generated by ai_desktop_server_container.sh"
    echo "# Unsloth Studio: https://github.com/unslothai/unsloth"
    echo "services:"
    echo "  unsloth:"
    echo "    image: \"${image}\""
    echo "    container_name: unsloth"
    echo "    restart: \"${restart}\""
    write_limit_lines "${mem_limit}" "${cpus}"
    if [[ -n "${shm_size}" ]]; then
      echo "    shm_size: \"${shm_size}\""
    fi
    echo "    ipc: host"
    echo "    ports:"
    echo "      - \"${studio_port}:8000\""
    echo "      - \"${jupyter_port}:8888\""
    echo "      - \"${ssh_port}:22\""
    echo "    environment:"
    echo "      - JUPYTER_PORT=8888"
    echo "      - JUPYTER_PASSWORD=${password}"
    echo "      - HF_HOME=/workspace/huggingface-cache"
    echo "      - HF_HUB_CACHE=/workspace/huggingface-cache/hub"
    if [[ "${profile}" == nvidia* ]]; then
      echo "      - NVIDIA_VISIBLE_DEVICES=all"
      echo "      - NVIDIA_DRIVER_CAPABILITIES=compute,utility"
    fi
    echo "    volumes:"
    echo "      - \"${work_dir}:/workspace/work\""
    echo "      - \"${datasets_dir}:/workspace/datasets\""
    echo "      - \"${outputs_dir}:/workspace/outputs\""
    echo "      - \"${models_dir}:/workspace/models\""
    echo "      - \"${models_dir}:/workspace/studio/models\""
    echo "      - \"${models_dir}:/workspace/work/models\""
    echo "      - \"${models_dir}:/home/unsloth/models\""
    echo "      - \"${models_dir}:/models\""
    echo "      - \"${hf_cache_dir}:/workspace/huggingface-cache\""
    echo "      - \"${gguf_dir}:/workspace/gguf\""
    if [[ -n "${comfy_models_dir}" ]]; then
      echo "      - \"${comfy_models_dir}:/mnt/comfyui-models:ro\""
    fi
    write_unsloth_gpu_lines "${profile}"
  } >"${tmp}"
}

configure_open_webui() {
  local project="$1"
  local tmp
  local port default_port image restart mem_limit cpus
  section "${project} konfigurieren"
  default_port="$(installed_port_for "${project}" "8080" "${OPEN_WEBUI_DEFAULT_PORT}")"
  port="$(ask_port "Open WebUI Host-Port" "${default_port}")"
  if [[ "${port}" != "${default_port}" || ! -f "$(project_compose_file "${project}")" ]]; then
    warn_port_if_used "${port}"
  fi
  image="$(ask_value "Open WebUI Image" "${OPEN_WEBUI_DEFAULT_IMAGE}")"
  restart="$(ask_restart_policy "${DEFAULT_RESTART_POLICY}")"
  mem_limit="$(ask_optional_value "mem_limit fuer Open WebUI, z.B. 1g")"
  cpus="$(ask_optional_value "cpus fuer Open WebUI, z.B. 4")"
  tmp="$(mktemp)"
  generate_open_webui_compose "${tmp}" "${port}" "${image}" "${restart}" "${mem_limit}" "${cpus}"
  install_compose_file "${project}" "${tmp}"
  run_root install -d -m 0775 "$(project_dir "${project}")/data"
  rm -f "${tmp}"
}

configure_open_webui_ollama() {
  local project="$1"
  local tmp
  local web_port ollama_port default_web_port default_ollama_port web_image ollama_image restart web_mem web_cpus ollama_mem ollama_cpus
  section "${project} konfigurieren"
  default_web_port="$(installed_port_for "${project}" "8080" "${OPEN_WEBUI_DEFAULT_PORT}")"
  web_port="$(ask_port "Open WebUI Host-Port" "${default_web_port}")"
  if [[ "${web_port}" != "${default_web_port}" || ! -f "$(project_compose_file "${project}")" ]]; then
    warn_port_if_used "${web_port}"
  fi
  default_ollama_port="$(installed_port_for "${project}" "11434" "${OLLAMA_DEFAULT_PORT}")"
  ollama_port="$(ask_port "Ollama Host-Port" "${default_ollama_port}")"
  if [[ "${ollama_port}" != "${default_ollama_port}" || ! -f "$(project_compose_file "${project}")" ]]; then
    warn_port_if_used "${ollama_port}"
  fi
  web_image="$(ask_value "Open WebUI Image" "${OPEN_WEBUI_OLLAMA_DEFAULT_IMAGE}")"
  ollama_image="$(ask_value "Ollama Image" "${OLLAMA_DEFAULT_IMAGE}")"
  restart="$(ask_restart_policy "${DEFAULT_RESTART_POLICY}")"
  web_mem="$(ask_optional_value "mem_limit fuer Open WebUI, z.B. 1g")"
  web_cpus="$(ask_optional_value "cpus fuer Open WebUI, z.B. 4")"
  ollama_mem="$(ask_optional_value "mem_limit fuer Ollama, z.B. 28g")"
  ollama_cpus="$(ask_optional_value "cpus fuer Ollama, z.B. 4")"
  tmp="$(mktemp)"
  generate_open_webui_ollama_compose "${tmp}" "${web_port}" "${ollama_port}" "${web_image}" "${ollama_image}" "${restart}" "${web_mem}" "${web_cpus}" "${ollama_mem}" "${ollama_cpus}"
  install_compose_file "${project}" "${tmp}"
  run_root install -d -m 0775 "$(project_dir "${project}")/data" "$(project_dir "${project}")/ollama"
  rm -f "${tmp}"
}

ensure_unsloth_dirs() {
  local work_dir="$1"
  local datasets_dir="$2"
  local outputs_dir="$3"
  local models_dir="$4"
  local hf_cache_dir="$5"
  local gguf_dir="$6"
  run_root install -d -m 0775 "${work_dir}" "${datasets_dir}" "${outputs_dir}" "${models_dir}" "${hf_cache_dir}" "${gguf_dir}"
}

link_one_model_dir() {
  local source_dir="$1"
  local link_path="$2"
  if [[ -L "${link_path}" ]]; then
    local existing_target
    existing_target="$(readlink "${link_path}" || true)"
    if [[ "${existing_target}" == /workspace/huggingface-cache/* ]]; then
      return 0
    fi
    echo "Aktualisiere HF-Link: ${link_path}"
    run_root rm -f "${link_path}"
  elif [[ -e "${link_path}" ]]; then
    return 0
  fi
  run_root install -d -m 0775 "$(dirname "${link_path}")"
  run_root ln -s "${source_dir}" "${link_path}"
  echo "HF-Link: ${link_path} -> ${source_dir}"
}

link_hf_snapshots_to_models() {
  local models_dir="$1"
  local hf_cache_dir="$2"
  local found="no"
  local first_container_snapshot=""

  if [[ ! -d "${hf_cache_dir}" ]]; then
    echo "HF-Cache nicht gefunden: ${hf_cache_dir}"
    return 0
  fi

  echo "Suche Hugging-Face Snapshots mit config.json in: ${hf_cache_dir}"
  while IFS= read -r -d '' config_file; do
    local snapshot_dir snapshots_dir model_cache_dir marker repo namespace name nested_link flat_link rel_snapshot container_snapshot
    snapshot_dir="$(dirname "${config_file}")"
    snapshots_dir="$(dirname "${snapshot_dir}")"
    model_cache_dir="$(dirname "${snapshots_dir}")"
    marker="$(basename "${model_cache_dir}")"
    if [[ "${marker}" != models--* ]]; then
      continue
    fi

    repo="${marker#models--}"
    found="yes"
    rel_snapshot="${snapshot_dir#${hf_cache_dir}/}"
    container_snapshot="/workspace/huggingface-cache/${rel_snapshot}"
    if [[ -z "${first_container_snapshot}" ]]; then
      first_container_snapshot="${container_snapshot}"
    fi

    flat_link="${models_dir}/${repo//--/__}"
    link_one_model_dir "${container_snapshot}" "${flat_link}"

    if [[ "${repo}" == *"--"* ]]; then
      namespace="${repo%%--*}"
      name="${repo#*--}"
      nested_link="${models_dir}/${namespace}/${name}"
      link_one_model_dir "${container_snapshot}" "${nested_link}"
    fi
  done < <(find -L "${hf_cache_dir}" -type f -name config.json -path "*/snapshots/*/config.json" -print0 2>/dev/null)

  if [[ "${found}" == "no" ]]; then
    echo "Keine HF-Snapshot-Modelle mit config.json gefunden."
    echo "Hinweis: GGUF-Dateien allein werden von diesem lokalen Modellscan meist nicht als trainierbares HF-Modell erkannt."
    return 0
  fi

  if [[ -n "${first_container_snapshot}" && ! -e "${models_dir}/my-model" && ! -L "${models_dir}/my-model" ]]; then
    if ask_yes_no "Zusaetzlich '${models_dir}/my-model' als Schnell-Link auf das erste gefundene Modell setzen?" "y"; then
      link_one_model_dir "${first_container_snapshot}" "${models_dir}/my-model"
    fi
  fi
}

configure_unsloth() {
  local project="$1"
  local tmp target_dir
  local studio_port jupyter_port ssh_port default_studio_port default_jupyter_port default_ssh_port
  local image restart mem_limit cpus shm_size password profile
  local work_dir datasets_dir outputs_dir models_dir hf_cache_dir gguf_dir comfy_models_dir

  target_dir="$(project_dir "${project}")"
  section "${project} konfigurieren"

  default_studio_port="${UNSLOTH_DEFAULT_STUDIO_PORT}"
  studio_port="$(ask_port "Unsloth Studio Host-Port" "${default_studio_port}")"
  if [[ "${studio_port}" != "${default_studio_port}" || ! -f "$(project_compose_file "${project}")" ]]; then
    warn_port_if_used "${studio_port}"
  fi

  default_jupyter_port="${UNSLOTH_DEFAULT_JUPYTER_PORT}"
  jupyter_port="$(ask_port "Jupyter Lab Host-Port" "${default_jupyter_port}")"
  if [[ "${jupyter_port}" != "${default_jupyter_port}" || ! -f "$(project_compose_file "${project}")" ]]; then
    warn_port_if_used "${jupyter_port}"
  fi

  default_ssh_port="$(installed_port_for "${project}" "22" "${UNSLOTH_DEFAULT_SSH_PORT}")"
  ssh_port="$(ask_port "Unsloth SSH Host-Port" "${default_ssh_port}")"
  if [[ "${ssh_port}" != "${default_ssh_port}" || ! -f "$(project_compose_file "${project}")" ]]; then
    warn_port_if_used "${ssh_port}"
  fi

  image="$(ask_value "Unsloth Image" "${UNSLOTH_DEFAULT_IMAGE}")"
  restart="$(ask_restart_policy "${DEFAULT_RESTART_POLICY}")"
  mem_limit="$(ask_optional_value "mem_limit fuer Unsloth, z.B. 96g")"
  cpus="$(ask_optional_value "cpus fuer Unsloth, z.B. 12")"
  shm_size="$(ask_optional_value "shm_size fuer Training, z.B. 16g" "${UNSLOTH_DEFAULT_SHM_SIZE}")"
  password="$(ask_value "JUPYTER_PASSWORD" "${UNSLOTH_DEFAULT_PASSWORD}")"
  profile="$(ask_unsloth_gpu_profile)"

  echo
  echo "Lokale Pfade fuer Training/Modelle:"
  work_dir="$(ask_value "Workspace/Notebooks" "${target_dir}/work")"
  datasets_dir="$(ask_value "Datasets" "${target_dir}/datasets")"
  outputs_dir="$(ask_value "Training Outputs/Checkpoints" "${target_dir}/outputs")"
  models_dir="$(ask_value "Lokale Modelle (Unsloth Studio sucht in /workspace/work/models)" "${work_dir}/models")"
  hf_cache_dir="$(ask_value "Hugging-Face Cache" "${AI_BASE_DIR}/vllm_webgui/huggingface-cache")"
  gguf_dir="$(ask_value "GGUF Modelle" "${AI_BASE_DIR}/gguf")"
  comfy_models_dir="$(ask_optional_value "ComfyUI Modelle read-only unter /mnt/comfyui-models einbinden" "${AI_BASE_DIR}/ComfyUI/models")"

  ensure_unsloth_dirs "${work_dir}" "${datasets_dir}" "${outputs_dir}" "${models_dir}" "${hf_cache_dir}" "${gguf_dir}"
  if ask_yes_no "HF-Cache-Snapshots als lokale Modelle unter '${models_dir}' verlinken?" "y"; then
    link_hf_snapshots_to_models "${models_dir}" "${hf_cache_dir}"
  fi

  tmp="$(mktemp)"
  generate_unsloth_compose "${tmp}" "${studio_port}" "${jupyter_port}" "${ssh_port}" "${image}" "${restart}" "${mem_limit}" "${cpus}" "${shm_size}" "${password}" "${profile}" "${work_dir}" "${datasets_dir}" "${outputs_dir}" "${models_dir}" "${hf_cache_dir}" "${gguf_dir}" "${comfy_models_dir}"
  install_compose_file "${project}" "${tmp}"
  rm -f "${tmp}"
}

install_or_repair_project() {
  local project="$1"
  ensure_dependencies
  if ! compose_file_source "${project}" >/dev/null 2>&1; then
    echo "Warnung: Quell-Compose fehlt fuer ${project}: ${SOURCE_CONTAINER_DIR}/${project}/docker-compose.yml"
    echo "Das Script erzeugt die Compose-Datei trotzdem aus den Eingaben."
  fi
  case "${project}" in
    open_webui) configure_open_webui "${project}" ;;
    open_webui_ollama) configure_open_webui_ollama "${project}" ;;
    unsloth) configure_unsloth "${project}" ;;
    *) echo "Unbekanntes Projekt: ${project}"; return 1 ;;
  esac
  compose_up "${project}"
  echo
  echo "${project} gestartet."
}

uninstall_project() {
  local project="$1"
  local target_dir
  target_dir="$(project_dir "${project}")"
  section "${project} deinstallieren"
  if ask_yes_no "Datenordner/Bind-Mounts fuer ${project} loeschen? (${target_dir})" "n"; then
    compose_down "${project}" "y"
    echo "Loesche ${target_dir}"
    run_root rm -rf "${target_dir}"
  else
    compose_down "${project}" "n"
    echo "Daten bleiben erhalten: ${target_dir}"
  fi
}

print_project_summary() {
  local project="$1"
  local file
  file="$(project_compose_file "${project}")"
  echo
  echo "${project}:"
  echo "  Compose: ${file}"
  echo "  Status:  $(docker_status "${project}")"
  if [[ -f "${file}" ]]; then
    local port jupyter_port ssh_port
    if [[ "${project}" == "unsloth" ]]; then
      port="$(installed_port_for "${project}" "8000" "${UNSLOTH_DEFAULT_STUDIO_PORT}")"
      jupyter_port="$(installed_port_for "${project}" "8888" "${UNSLOTH_DEFAULT_JUPYTER_PORT}")"
      ssh_port="$(installed_port_for "${project}" "22" "${UNSLOTH_DEFAULT_SSH_PORT}")"
      echo "  Studio lokal: http://127.0.0.1:${port}/"
      echo "  Studio Netz:  http://$(primary_lan_ip):${port}/"
      echo "  Jupyter lokal: http://127.0.0.1:${jupyter_port}/"
      echo "  Jupyter Netz:  http://$(primary_lan_ip):${jupyter_port}/"
      echo "  SSH Port:     ${ssh_port}"
    else
      port="$(grep -E '^[[:space:]]+- "[0-9]+:8080"' "${file}" | head -n1 | sed -E 's/.*"([0-9]+):8080".*/\1/' || true)"
      if [[ -n "${port}" ]]; then
        echo "  Lokal:   http://127.0.0.1:${port}/"
        echo "  Netz:    http://$(primary_lan_ip):${port}/"
      fi
    fi
  fi
}

main() {
  scan_status
  for project in "${PROJECTS[@]}"; do
    section "${project}"
    local action
    action="$(choose_action "${project}")"
    case "${action}" in
      install|repair) install_or_repair_project "${project}" ;;
      uninstall) uninstall_project "${project}" ;;
      skip) echo "${project}: uebersprungen." ;;
    esac
  done
  section "Fertig"
  scan_status
  for project in "${PROJECTS[@]}"; do
    print_project_summary "${project}"
  done
  echo
  echo "Start: chmod +x ./ai_desktop_server_container.sh && ./ai_desktop_server_container.sh"
}

main "$@"
