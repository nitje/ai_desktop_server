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
STUDIO_2D3D_DEFAULT_FRONTEND_PORT="${STUDIO_2D3D_DEFAULT_FRONTEND_PORT:-13000}"
STUDIO_2D3D_DEFAULT_API_PORT="${STUDIO_2D3D_DEFAULT_API_PORT:-48080}"
STUDIO_2D3D_DEFAULT_SHM_SIZE="${STUDIO_2D3D_DEFAULT_SHM_SIZE:-16gb}"
MESH4PRINT_DEFAULT_PORT="${MESH4PRINT_DEFAULT_PORT:-${MESH2PRINT_DEFAULT_PORT:-13100}}"
MESH4PRINT_DEFAULT_MEMORY_MB="${MESH4PRINT_DEFAULT_MEMORY_MB:-${MESH2PRINT_DEFAULT_MEMORY_MB:-8192}}"
MESH4PRINT_DEFAULT_TIMEOUT_SECONDS="${MESH4PRINT_DEFAULT_TIMEOUT_SECONDS:-${MESH2PRINT_DEFAULT_TIMEOUT_SECONDS:-1800}}"
MESH4PRINT_DEFAULT_SHELL_THICKNESS_FACTOR="${MESH4PRINT_DEFAULT_SHELL_THICKNESS_FACTOR:-${MESH2PRINT_DEFAULT_SHELL_THICKNESS_FACTOR:-0.006}}"
MESH4PRINT_DEFAULT_ENABLE_AGGRESSIVE_MICRO_PRUNE="${MESH4PRINT_DEFAULT_ENABLE_AGGRESSIVE_MICRO_PRUNE:-${MESH2PRINT_DEFAULT_ENABLE_AGGRESSIVE_MICRO_PRUNE:-0}}"
MESH4PRINT_DEFAULT_MICRO_PRUNE_SECONDS="${MESH4PRINT_DEFAULT_MICRO_PRUNE_SECONDS:-${MESH2PRINT_DEFAULT_MICRO_PRUNE_SECONDS:-120}}"
MESH4PRINT_DEFAULT_MICRO_PRUNE_TRIALS="${MESH4PRINT_DEFAULT_MICRO_PRUNE_TRIALS:-${MESH2PRINT_DEFAULT_MICRO_PRUNE_TRIALS:-24}}"
MESH4PRINT_DEFAULT_MICRO_SINGLE_TRIALS="${MESH4PRINT_DEFAULT_MICRO_SINGLE_TRIALS:-${MESH2PRINT_DEFAULT_MICRO_SINGLE_TRIALS:-16}}"
DEFAULT_RESTART_POLICY="${DEFAULT_RESTART_POLICY:-unless-stopped}"
PROJECTS=(open_webui open_webui_ollama unsloth vllm_mcp_manager huggingface_mirror)
DEV_MODE="no"
SELECTED_COMPOSE_PROFILE=""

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

ask_optional_token() {
  local prompt="$1"
  local current="${2:-}"
  local value
  if [[ -n "${current}" ]]; then
    read -r -p "${prompt} [gesetzt, leer = behalten, - = entfernen]: " value
    if [[ "${value}" == "-" ]]; then
      echo ""
    else
      echo "${value:-${current}}"
    fi
  else
    read -r -p "${prompt} [leer = nicht setzen]: " value
    echo "${value}"
  fi
}

env_file_value() {
  local file="$1"
  local key="$2"
  if [[ -f "${file}" ]]; then
    grep -E "^${key}=" "${file}" 2>/dev/null | tail -n1 | cut -d= -f2- || true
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
    echo "Bitte einen Port von 1 bis 65535 eingeben." >&2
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

ask_2d3d_gpu_profile() {
  local choice
  echo "2D to 3D Studio GPU-Profil:" >&2
  echo "1) gpu24 - 24 GB Standardprofil" >&2
  echo "2) gpu32 - 32 GB Normalprofil" >&2
  echo "3) gpu96 - 96 GB High-Profil" >&2
  while true; do
    read -r -p "2D-to-3D Profil Auswahl [1]: " choice
    choice="${choice:-1}"
    case "${choice}" in
      1|gpu24) echo "gpu24"; return 0 ;;
      2|gpu32) echo "gpu32"; return 0 ;;
      3|gpu96) echo "gpu96"; return 0 ;;
      *) echo "Bitte 1, 2, 3 oder gpu24, gpu32, gpu96 eingeben." >&2 ;;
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
  elif [[ -f "${SOURCE_CONTAINER_DIR}/${project}/compose.yaml" ]]; then
    echo "${SOURCE_CONTAINER_DIR}/${project}/compose.yaml"
  elif [[ -f "${SOURCE_CONTAINER_DIR}/${project}/compose.yml" ]]; then
    echo "${SOURCE_CONTAINER_DIR}/${project}/compose.yml"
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

compose_project_name() {
  echo "$1" | tr '[:upper:]' '[:lower:]'
}

project_requires_build_context() {
  [[ "$1" == "2D_to_3D_Studio" || "$1" == "mesh4print" || "$1" == "vllm_mcp_manager" || "$1" == "huggingface_mirror" ]]
}

project_installed() {
  local project="$1"
  if [[ -f "$(project_compose_file "${project}")" ]]; then
    return 0
  fi
  if command_ok docker; then
    local compose_project
    compose_project="$(compose_project_name "${project}")"
    docker ps -a --filter "label=com.docker.compose.project=${compose_project}" --format '{{.ID}}' 2>/dev/null | grep -q .
    return $?
  fi
  return 1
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
  names="$(docker ps --filter "label=com.docker.compose.project=$(compose_project_name "${project}")" --format '{{.Names}}' 2>/dev/null || true)"
  count="$(printf "%s\n" "${names}" | sed '/^$/d' | wc -l | tr -d ' ')"
  if [[ "${count}" != "0" ]]; then
    echo "running (${count})"
    return
  fi
  names="$(docker ps -a --filter "label=com.docker.compose.project=$(compose_project_name "${project}")" --format '{{.Names}}' 2>/dev/null || true)"
  count="$(printf "%s\n" "${names}" | sed '/^$/d' | wc -l | tr -d ' ')"
  if [[ "${count}" != "0" ]]; then
    echo "stopped (${count})"
    return
  fi
  echo "fehlt"
}

force_remove_compose_project_containers() {
  local compose_project="$1"
  local ids=()
  while IFS= read -r id; do
    [[ -n "${id}" ]] && ids+=("${id}")
  done < <(run_root docker ps -aq --filter "label=com.docker.compose.project=${compose_project}" 2>/dev/null || true)
  if ((${#ids[@]} > 0)); then
    echo "Entferne verbliebene Container fuer Compose-Projekt ${compose_project}."
    run_root docker rm -f "${ids[@]}"
  fi
}

remove_compose_project_volumes() {
  local compose_project="$1"
  local volumes=()
  while IFS= read -r volume; do
    [[ -n "${volume}" ]] && volumes+=("${volume}")
  done < <(run_root docker volume ls -q --filter "label=com.docker.compose.project=${compose_project}" 2>/dev/null || true)
  if ((${#volumes[@]} > 0)); then
    echo "Entferne Volumes fuer Compose-Projekt ${compose_project}."
    if ! run_root docker volume rm "${volumes[@]}"; then
      echo "Volumes konnten nicht vollstaendig entfernt werden. Pruefe verbliebene Container:"
      run_root docker ps -a --filter "label=com.docker.compose.project=${compose_project}"
      return 1
    fi
  fi
}

remove_compose_project_networks() {
  local compose_project="$1"
  local networks=()
  while IFS= read -r network; do
    [[ -n "${network}" ]] && networks+=("${network}")
  done < <(run_root docker network ls -q --filter "label=com.docker.compose.project=${compose_project}" 2>/dev/null || true)
  if ((${#networks[@]} > 0)); then
    echo "Entferne Netzwerke fuer Compose-Projekt ${compose_project}."
    run_root docker network rm "${networks[@]}" || true
  fi
}

remove_compose_project_leftovers() {
  local compose_project="$1"
  local remove_volumes="${2:-n}"
  force_remove_compose_project_containers "${compose_project}"
  if [[ "${remove_volumes}" == "y" ]]; then
    remove_compose_project_volumes "${compose_project}"
    remove_compose_project_networks "${compose_project}"
  fi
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
  local compose_project
  compose_project="$(compose_project_name "${project}")"
  if [[ ! -f "${file}" ]]; then
    remove_compose_project_leftovers "${compose_project}" "${remove_volumes}"
    return 0
  fi
  local cmd
  local profile_args=()
  cmd="$(compose_cmd)"
  if [[ "${project}" == "2D_to_3D_Studio" ]]; then
    profile_args=(--profile gpu24 --profile gpu32 --profile gpu96)
  fi
  if [[ "${cmd}" == "docker compose" ]]; then
    if [[ "${remove_volumes}" == "y" ]]; then
      run_root docker compose -f "${file}" -p "${compose_project}" "${profile_args[@]}" down --remove-orphans -v
    else
      run_root docker compose -f "${file}" -p "${compose_project}" "${profile_args[@]}" down --remove-orphans
    fi
  else
    if [[ "${remove_volumes}" == "y" ]]; then
      run_root docker-compose -f "${file}" -p "${compose_project}" "${profile_args[@]}" down --remove-orphans -v
    else
      run_root docker-compose -f "${file}" -p "${compose_project}" "${profile_args[@]}" down --remove-orphans
    fi
  fi
  remove_compose_project_leftovers "${compose_project}" "${remove_volumes}"
}

compose_up() {
  local project="$1"
  local profile="${2:-}"
  local file
  file="$(project_compose_file "${project}")"
  local cmd
  local compose_project
  local profile_args=()
  cmd="$(compose_cmd)"
  compose_project="$(compose_project_name "${project}")"
  if [[ -n "${profile}" ]]; then
    profile_args=(--profile "${profile}")
  fi
  if [[ "${cmd}" == "docker compose" ]]; then
    if project_requires_build_context "${project}"; then
      run_root docker compose -f "${file}" -p "${compose_project}" "${profile_args[@]}" up -d --build --force-recreate
    else
      run_root docker compose -f "${file}" -p "${compose_project}" pull
      run_root docker compose -f "${file}" -p "${compose_project}" up -d --force-recreate
    fi
  else
    if project_requires_build_context "${project}"; then
      run_root docker-compose -f "${file}" -p "${compose_project}" "${profile_args[@]}" up -d --build --force-recreate
    else
      run_root docker-compose -f "${file}" -p "${compose_project}" pull
      run_root docker-compose -f "${file}" -p "${compose_project}" up -d --force-recreate
    fi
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

install_project_source_tree() {
  local project="$1"
  local source_dir target_dir source_compose
  local -a rsync_args=(-a)
  source_dir="${SOURCE_CONTAINER_DIR}/${project}"
  target_dir="$(project_dir "${project}")"
  source_compose="$(compose_file_source "${project}")"
  if [[ ! -d "${source_dir}" ]]; then
    echo "Quellordner fehlt: ${source_dir}"
    return 1
  fi
  run_root install -d -m 0755 "${target_dir}"
  if command_ok rsync; then
    if [[ "${project}" != "vllm_mcp_manager" && "${project}" != "huggingface_mirror" ]]; then
      rsync_args+=(--delete)
    fi
    run_root rsync "${rsync_args[@]}" \
      --exclude "/.env" \
      --exclude "/env.txt" \
      --exclude "/models/" \
      --exclude "/root/.ssh/" \
      --exclude "/zertifikat/" \
      --exclude "/volume2/" \
      --exclude ".venv/" \
      --exclude "__pycache__/" \
      --exclude ".pytest_cache/" \
      --exclude "data/*" \
      --include "data/.gitkeep" \
      "${source_dir}/" "${target_dir}/"
  else
    (
      cd "${source_dir}"
      tar \
        --exclude "./.env" \
        --exclude "./env.txt" \
        --exclude "./models" \
        --exclude "./root/.ssh" \
        --exclude "./zertifikat" \
        --exclude "./volume2" \
        --exclude "./.venv" \
        --exclude "./__pycache__" \
        --exclude "./.pytest_cache" \
        --exclude "./data/*" \
        -cf - .
    ) | run_root tar -xf - -C "${target_dir}"
  fi
  run_root install -m 0644 "${source_compose}" "$(project_compose_file "${project}")"
}

installer_owner_ids() {
  local uid gid
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
    uid="$(id -u "${SUDO_USER}")"
    gid="$(id -g "${SUDO_USER}")"
  else
    uid="$(stat -c '%u' "${SCRIPT_DIR}")"
    gid="$(stat -c '%g' "${SCRIPT_DIR}")"
  fi
  if [[ "${uid}" == "0" ]]; then
    uid="1000"
    gid="1000"
  fi
  printf '%s %s\n' "${uid}" "${gid}"
}

random_hex_token() {
  od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
}

ask_env_secret() {
  local key="$1"
  local default="$2"
  local value
  if [[ -n "${default}" ]]; then
    read -r -s -p "${key} [gesetzt, Enter = behalten, - = entfernen]: " value
  else
    read -r -s -p "${key} [leer = nicht setzen]: " value
  fi
  echo >&2
  if [[ "${value}" == "-" ]]; then
    printf '\n'
  else
    printf '%s\n' "${value:-${default}}"
  fi
}

ask_example_env_value() {
  local key="$1"
  local default="$2"
  local optional="$3"
  local value
  while true; do
    if [[ "${key}" == "MCP_MANAGER_TOKEN" ]]; then
      if [[ -z "${default}" ]]; then
        default="$(random_hex_token)"
        read -r -s -p "${key} [Enter = zufaellig generieren, Eingabe verborgen]: " value
        echo >&2
        value="${value:-${default}}"
      else
        value="$(ask_env_secret "${key}" "${default}")"
      fi
      if ((${#value} < 32)); then
        echo "${key} muss mindestens 32 Zeichen haben." >&2
        continue
      fi
    elif [[ "${key}" == "VLLM_API_KEY" ]]; then
      value="$(ask_env_secret "${key}" "${default}")"
    elif [[ "${key}" == *PORT ]]; then
      if [[ "${optional}" == "yes" && -z "${default}" ]]; then
        value="$(ask_optional_value "${key}")"
        if [[ -z "${value}" ]]; then
          printf '\n'
          return 0
        fi
      else
        value="$(ask_port "${key}" "${default}")"
      fi
      if [[ ! "${value}" =~ ^[0-9]+$ ]] || ((value < 1 || value > 65535)); then
        echo "${key}: Port muss zwischen 1 und 65535 liegen." >&2
        continue
      fi
    elif [[ "${optional}" == "yes" ]]; then
      value="$(ask_optional_value "${key}" "${default}")"
    else
      value="$(ask_value "${key}" "${default}")"
    fi

    if [[ "${value}" == *'$'* || "${value}" == *'#'* || "${value}" == *\"* || "${value}" == *\'* || "${value}" == *$'\r'* ]]; then
      echo "${key}: Dollarzeichen, Raute und Anfuehrungszeichen sind in diesen .env-Werten nicht erlaubt." >&2
      continue
    fi
    if [[ "${key}" == "PUID" || "${key}" == "PGID" ]]; then
      if [[ ! "${value}" =~ ^[0-9]+$ ]] || { [[ "${key}" == "PUID" ]] && ((value == 0)); }; then
        echo "${key} muss eine gueltige numerische ID sein (PUID > 0)." >&2
        continue
      fi
    fi
    printf '%s\n' "${value}"
    return 0
  done
}

configure_example_env() {
  local project="$1"
  local source="${SOURCE_CONTAINER_DIR}/${project}/.env.example"
  local target_dir target_env line key example optional default value lan_ip owner_uid owner_gid
  local tmp old_key host_http host_https old_host_http old_host_https model_path
  local -a keys=()
  local -A values=() optional_keys=()

  if [[ ! -f "${source}" ]]; then
    echo "Beispielkonfiguration fehlt: ${source}"
    return 1
  fi
  target_dir="$(project_dir "${project}")"
  target_env="${target_dir}/.env"
  IFS=' ' read -r owner_uid owner_gid < <(installer_owner_ids)
  lan_ip="$(primary_lan_ip)"

  echo "Werte aus ${source} konfigurieren (Enter behaelt vorhandene Werte)."
  if [[ "${project}" == "huggingface_mirror" ]]; then
    echo "Optionale *_FILE-Werte sind Pfade im Container; die Dateien muessen dort gemountet sein."
  fi
  while IFS= read -r line <&3 || [[ -n "${line}" ]]; do
    optional="no"
    if [[ "${line}" =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      example="${BASH_REMATCH[2]}"
    elif [[ "${line}" =~ ^#[[:space:]]+([A-Z][A-Z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      example=""
      optional="yes"
    else
      continue
    fi

    default="$(env_file_value "${target_env}" "${key}")"
    if [[ -z "${default}" && "${optional}" != "yes" ]]; then
      default="${example}"
      case "${project}:${key}" in
        vllm_mcp_manager:MCP_MANAGER_TOKEN) default="" ;;
        vllm_mcp_manager:MCP_ALLOWED_HOSTS)
          default="localhost:${values[MCP_PORT]},127.0.0.1:${values[MCP_PORT]}"
          [[ -z "${lan_ip}" ]] || default+=",${lan_ip}:${values[MCP_PORT]}"
          ;;
        huggingface_mirror:PUID) default="${owner_uid}" ;;
        huggingface_mirror:PGID) default="${owner_gid}" ;;
        huggingface_mirror:TLS_SAN)
          [[ -z "${lan_ip}" ]] || default+=",IP:${lan_ip}"
          ;;
      esac
    fi
    value="$(ask_example_env_value "${key}" "${default}" "${optional}")"
    keys+=("${key}")
    values["${key}"]="${value}"
    optional_keys["${key}"]="${optional}"
  done 3< "${source}"

  if [[ "${project}" == "vllm_mcp_manager" ]]; then
    if [[ ! -f "${target_env}" || "${values[MCP_PORT]}" != "$(env_file_value "${target_env}" "MCP_PORT")" ]]; then
      warn_port_if_used "${values[MCP_PORT]}"
    fi
  else
    host_http="${values[HOST_HTTP_PORT]:-${values[HTTP_PORT]}}"
    host_https="${values[HOST_HTTPS_PORT]:-${values[HTTPS_PORT]}}"
    if (( values[HTTP_PORT] < 1024 || values[HTTPS_PORT] < 1024 )); then
      echo "HTTP_PORT und HTTPS_PORT muessen mindestens 1024 sein."
      return 1
    fi
    if [[ "${host_http}" == "${host_https}" || "${values[HTTP_PORT]}" == "${values[HTTPS_PORT]}" ]]; then
      echo "HTTP- und HTTPS-Ports muessen verschieden sein."
      return 1
    fi
    if [[ ! "${values[AUTO_UPDATE_HOURS]}" =~ ^[0-9]+$ ]] || (( values[AUTO_UPDATE_HOURS] < 1 || values[AUTO_UPDATE_HOURS] > 8760 )); then
      echo "AUTO_UPDATE_HOURS muss zwischen 1 und 8760 liegen."
      return 1
    fi
    old_host_http="$(env_file_value "${target_env}" "HOST_HTTP_PORT")"
    old_host_https="$(env_file_value "${target_env}" "HOST_HTTPS_PORT")"
    old_host_http="${old_host_http:-$(env_file_value "${target_env}" "HTTP_PORT")}"
    old_host_https="${old_host_https:-$(env_file_value "${target_env}" "HTTPS_PORT")}"
    if [[ ! -f "${target_env}" || "${host_http}" != "${old_host_http}" ]]; then
      warn_port_if_used "${host_http}"
    fi
    if [[ ! -f "${target_env}" || "${host_https}" != "${old_host_https}" ]]; then
      warn_port_if_used "${host_https}"
    fi
    model_path="${values[MODEL_HOST_PATH]}"
    if [[ -z "${model_path}" || "${model_path}" == "/" || "${model_path}" == ".." || "${model_path}" == ../* || "${model_path}" == */../* || "${model_path}" == */.. ]]; then
      echo "MODEL_HOST_PATH ist kein gueltiger Modellordner."
      return 1
    fi
  fi

  tmp="$(mktemp)"
  chmod 0600 "${tmp}"
  {
    for key in "${keys[@]}"; do
      if [[ -n "${values[$key]}" || "${optional_keys[$key]}" == "no" ]]; then
        printf '%s=%s\n' "${key}" "${values[$key]}"
      fi
    done
    if [[ -f "${target_env}" ]]; then
      while IFS= read -r line || [[ -n "${line}" ]]; do
        if [[ "${line}" =~ ^([A-Z][A-Z0-9_]*)= ]]; then
          old_key="${BASH_REMATCH[1]}"
          if [[ -z "${values[$old_key]+x}" ]]; then
            printf '%s\n' "${line}"
          fi
        fi
      done < "${target_env}"
    fi
  } > "${tmp}"
  if ! run_root install -m 0600 "${tmp}" "${target_env}"; then
    rm -f "${tmp}"
    return 1
  fi
  rm -f "${tmp}"

  if [[ "${project}" == "vllm_mcp_manager" ]]; then
    run_root install -d -m 0775 "${target_dir}/data"
  else
    model_path="${values[MODEL_HOST_PATH]}"
    if [[ "${model_path}" != /* ]]; then
      model_path="${target_dir}/${model_path#./}"
    fi
    run_root install -d -m 0775 "${target_dir}/root/.ssh" "${target_dir}/zertifikat" "${model_path}"
  fi
  echo "Konfiguration gespeichert: ${target_env} (Modus 0600)"
}

configure_example_project() {
  local project="$1"
  local target_dir
  target_dir="$(project_dir "${project}")"
  section "${project} konfigurieren"
  if [[ ! -f "$(project_compose_file "${project}")" ]] && project_installed "${project}"; then
    echo "Ein bestehendes Compose-Projekt ${project} wird bereits ausserhalb von ${target_dir} verwaltet."
    echo "Ein Neuaufbau hier wuerde vorhandene Bind-Mounts auf neue Ordner umstellen."
    echo "Bitte .env und Laufzeitdaten zuerst nach ${target_dir} migrieren, dann erneut reparieren."
    return 1
  fi
  install_project_source_tree "${project}"
  configure_example_env "${project}"
}

write_2d3d_env_file() {
  local target="$1"
  local frontend_port="$2"
  local api_port="$3"
  local gpu_device="$4"
  local restart="$5"
  local shm_size="$6"
  local hf_token="$7"
  local tmp
  tmp="$(mktemp)"
  {
    echo "APP_NAME=2D to 3D Studio"
    echo "APP_ENV=production"
    echo "APP_PORT=${api_port}"
    echo "FRONTEND_PORT=${frontend_port}"
    echo "RESTART_POLICY=${restart}"
    echo
    echo "DATA_DIR=/data"
    echo "MODELS_DIR=/models"
    echo "MODELS_MANIFEST_PATH=/models/models.runtime.yaml"
    echo "MODEL_SOURCES_PATH=/app/config/model_sources.yaml"
    echo "CACHE_DIR=/cache"
    echo "LOG_DIR=/logs"
    echo
    echo "DATABASE_URL=sqlite:////data/studio.db"
    echo "REDIS_URL=redis://redis:6379/0"
    echo
    echo "GPU_DEVICE_ID=${gpu_device}"
    echo "GPU_POLL_INTERVAL_SECONDS=2"
    echo "GPU_PROFILE=auto"
    echo "WORKER_SHM_SIZE=${shm_size}"
    echo
    echo "DEFAULT_MODEL_ID="
    echo "ALLOW_MODEL_DOWNLOADS=false"
    echo "ALLOW_UNVERIFIED_LICENSES=false"
    echo
    echo "MAX_UPLOAD_MB=25"
    echo "MAX_MODEL_UPLOAD_MB=102400"
    echo "MAX_CONCURRENT_GPU_JOBS=1"
    echo "MESH_COMPONENT_FACE_RATIO=0.01"
    echo "PROJECT_RETENTION_DAYS=0"
    echo
    echo "PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True"
    echo "HF_HOME=/root/.cache/huggingface"
    echo "HF_TOKEN=${hf_token}"
  } >"${tmp}"
  run_root install -m 0640 "${tmp}" "${target}"
  rm -f "${tmp}"
}

write_mesh4print_env_file() {
  local target="$1"
  local port="$2"
  local restart="$3"
  local memory_mb="$4"
  local timeout_seconds="$5"
  local shell_thickness_factor="$6"
  local tmp
  tmp="$(mktemp)"
  {
    echo "APP_NAME=Mesh4Print"
    echo "APP_ENV=production"
    echo "MESH4PRINT_PORT=${port}"
    echo "RESTART_POLICY=${restart}"
    echo
    echo "DATA_DIR=/data"
    echo "MESH4PRINT_MEMORY_MB=${memory_mb}"
    echo "MESH4PRINT_TIMEOUT_SECONDS=${timeout_seconds}"
    echo "MESH4PRINT_SHELL_THICKNESS_FACTOR=${shell_thickness_factor}"
    echo "MESH4PRINT_ENABLE_AGGRESSIVE_MICRO_PRUNE=${MESH4PRINT_DEFAULT_ENABLE_AGGRESSIVE_MICRO_PRUNE}"
    echo "MESH4PRINT_MICRO_PRUNE_SECONDS=${MESH4PRINT_DEFAULT_MICRO_PRUNE_SECONDS}"
    echo "MESH4PRINT_MICRO_PRUNE_TRIALS=${MESH4PRINT_DEFAULT_MICRO_PRUNE_TRIALS}"
    echo "MESH4PRINT_MICRO_SINGLE_TRIALS=${MESH4PRINT_DEFAULT_MICRO_SINGLE_TRIALS}"
    echo "MESH4PRINT_MESHREPAIR_BIN=${MESH4PRINT_MESHREPAIR_BIN:-meshrepair}"
    echo "MESH4PRINT_MESHREPAIR_TIMEOUT_SECONDS=${MESH4PRINT_MESHREPAIR_TIMEOUT_SECONDS:-900}"
  } >"${tmp}"
  run_root install -m 0640 "${tmp}" "${target}"
  rm -f "${tmp}"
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

configure_2d_to_3d_studio() {
  local project="$1"
  local target_dir
  local frontend_port api_port gpu_device restart shm_size profile hf_token current_hf_token

  target_dir="$(project_dir "${project}")"
  section "${project} konfigurieren"

  frontend_port="$(ask_port "2D to 3D Studio Frontend Host-Port" "${STUDIO_2D3D_DEFAULT_FRONTEND_PORT}")"
  if [[ "${frontend_port}" != "${STUDIO_2D3D_DEFAULT_FRONTEND_PORT}" || ! -f "$(project_compose_file "${project}")" ]]; then
    warn_port_if_used "${frontend_port}"
  fi

  api_port="$(ask_port "2D to 3D Studio API Host-Port" "${STUDIO_2D3D_DEFAULT_API_PORT}")"
  if [[ "${api_port}" != "${STUDIO_2D3D_DEFAULT_API_PORT}" || ! -f "$(project_compose_file "${project}")" ]]; then
    warn_port_if_used "${api_port}"
  fi

  profile="$(ask_2d3d_gpu_profile)"
  gpu_device="$(ask_value "GPU_DEVICE_ID" "0")"
  restart="$(ask_restart_policy "${DEFAULT_RESTART_POLICY}")"
  shm_size="$(ask_optional_value "shm_size fuer Worker, z.B. 16gb" "${STUDIO_2D3D_DEFAULT_SHM_SIZE}")"
  current_hf_token="$(env_file_value "${target_dir}/.env" "HF_TOKEN")"
  hf_token="$(ask_optional_token "HF_TOKEN fuer Hugging-Face Downloads" "${current_hf_token}")"

  install_project_source_tree "${project}"
  write_2d3d_env_file "${target_dir}/.env" "${frontend_port}" "${api_port}" "${gpu_device}" "${restart}" "${shm_size}" "${hf_token}"
  run_root install -d -m 0775 "${target_dir}/data"
  SELECTED_COMPOSE_PROFILE="${profile}"

  echo
  echo "Installiert nach: ${target_dir}"
  echo "Docker Compose Profil: ${profile}"
  echo "Hinweis: Modellgewichte werden nicht kopiert und bleiben im Docker-Volume studio-models bzw. unter /models."
}

cleanup_legacy_mesh2print_clone() {
  local legacy_project="mesh2print_clone"
  local legacy_dir
  legacy_dir="$(project_dir "${legacy_project}")"
  if [[ -f "$(project_compose_file "${legacy_project}")" ]] || docker ps -a --filter "label=com.docker.compose.project=${legacy_project}" --format '{{.ID}}' 2>/dev/null | grep -q .; then
    if ask_yes_no "Alte Mesh2Print-Clone Container/Netzwerke stoppen und entfernen?" "y"; then
      compose_down "${legacy_project}" "n"
    fi
  fi
}

maybe_rename_legacy_mesh4print_dir() {
  local target_dir="$1"
  local legacy_dir
  legacy_dir="$(project_dir "mesh2print_clone")"
  if [[ -d "${legacy_dir}" && ! -e "${target_dir}" ]]; then
    if ask_yes_no "Alten Installationsordner nach Mesh4Print umbenennen? (${legacy_dir} -> ${target_dir})" "y"; then
      run_root mv "${legacy_dir}" "${target_dir}"
    else
      echo "Alter Installationsordner bleibt erhalten: ${legacy_dir}"
    fi
  elif [[ -d "${legacy_dir}" ]]; then
    echo "Alter Installationsordner bleibt erhalten: ${legacy_dir}"
    echo "Neuer Installationsordner existiert bereits: ${target_dir}"
  fi
}

configure_mesh4print() {
  local project="$1"
  local target_dir port restart memory_mb timeout_seconds shell_thickness_factor

  target_dir="$(project_dir "${project}")"
  section "${project} konfigurieren"

  port="$(ask_port "Mesh4Print Host-Port" "${MESH4PRINT_DEFAULT_PORT}")"
  if [[ "${port}" != "${MESH4PRINT_DEFAULT_PORT}" || ! -f "$(project_compose_file "${project}")" ]]; then
    warn_port_if_used "${port}"
  fi

  restart="$(ask_restart_policy "${DEFAULT_RESTART_POLICY}")"
  memory_mb="$(ask_value "Mesh4Print Repair RAM-Limit in MB" "${MESH4PRINT_DEFAULT_MEMORY_MB}")"
  timeout_seconds="$(ask_value "Mesh4Print Repair Timeout in Sekunden" "${MESH4PRINT_DEFAULT_TIMEOUT_SECONDS}")"
  shell_thickness_factor="$(ask_value "Mesh4Print Shell/Solidify Thickness-Faktor" "${MESH4PRINT_DEFAULT_SHELL_THICKNESS_FACTOR}")"

  cleanup_legacy_mesh2print_clone
  maybe_rename_legacy_mesh4print_dir "${target_dir}"
  install_project_source_tree "${project}"
  write_mesh4print_env_file "${target_dir}/.env" "${port}" "${restart}" "${memory_mb}" "${timeout_seconds}" "${shell_thickness_factor}"
  run_root install -d -m 0775 "${target_dir}/data"

  echo
  echo "Installiert nach: ${target_dir}"
  echo "Hinweis: Mesh4Print nutzt einen eigenen Python-Container und keine Abhaengigkeiten von 2D_to_3D_Studio."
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
    vllm_mcp_manager|huggingface_mirror) configure_example_project "${project}" ;;
    2D_to_3D_Studio) configure_2d_to_3d_studio "${project}" ;;
    mesh4print) configure_mesh4print "${project}" ;;
    *) echo "Unbekanntes Projekt: ${project}"; return 1 ;;
  esac
  compose_up "${project}" "${SELECTED_COMPOSE_PROFILE}"
  SELECTED_COMPOSE_PROFILE=""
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
    elif [[ "${project}" == "2D_to_3D_Studio" ]]; then
      local api_port
      port="$(grep -E '^FRONTEND_PORT=' "$(project_dir "${project}")/.env" 2>/dev/null | tail -n1 | cut -d= -f2- || true)"
      api_port="$(grep -E '^APP_PORT=' "$(project_dir "${project}")/.env" 2>/dev/null | tail -n1 | cut -d= -f2- || true)"
      port="${port:-${STUDIO_2D3D_DEFAULT_FRONTEND_PORT}}"
      api_port="${api_port:-${STUDIO_2D3D_DEFAULT_API_PORT}}"
      echo "  Frontend lokal: http://127.0.0.1:${port}/"
      echo "  Frontend Netz:  http://$(primary_lan_ip):${port}/"
      echo "  API lokal:      http://127.0.0.1:${api_port}/api/health"
      echo "  API Netz:       http://$(primary_lan_ip):${api_port}/api/health"
    elif [[ "${project}" == "mesh4print" ]]; then
      port="$(grep -E '^MESH4PRINT_PORT=' "$(project_dir "${project}")/.env" 2>/dev/null | tail -n1 | cut -d= -f2- || true)"
      if [[ -z "${port}" ]]; then
        port="$(grep -E '^MESH2PRINT_PORT=' "$(project_dir "${project}")/.env" 2>/dev/null | tail -n1 | cut -d= -f2- || true)"
      fi
      port="${port:-${MESH4PRINT_DEFAULT_PORT}}"
      echo "  Lokal:   http://127.0.0.1:${port}/"
      echo "  Netz:    http://$(primary_lan_ip):${port}/"
      echo "  Health:  http://127.0.0.1:${port}/api/health"
    elif [[ "${project}" == "vllm_mcp_manager" ]]; then
      port="$(env_file_value "$(project_dir "${project}")/.env" "MCP_PORT")"
      port="${port:-16000}"
      echo "  Lokal:   http://127.0.0.1:${port}/"
      echo "  Netz:    http://$(primary_lan_ip):${port}/"
      echo "  MCP:     http://$(primary_lan_ip):${port}/mcp"
    elif [[ "${project}" == "huggingface_mirror" ]]; then
      local http_port https_port
      http_port="$(env_file_value "$(project_dir "${project}")/.env" "HOST_HTTP_PORT")"
      https_port="$(env_file_value "$(project_dir "${project}")/.env" "HOST_HTTPS_PORT")"
      http_port="${http_port:-$(env_file_value "$(project_dir "${project}")/.env" "HTTP_PORT")}"
      https_port="${https_port:-$(env_file_value "$(project_dir "${project}")/.env" "HTTPS_PORT")}"
      echo "  HTTP:    http://$(primary_lan_ip):${http_port:-49002}/"
      echo "  HTTPS:   https://$(primary_lan_ip):${https_port:-49003}/"
      echo "  Admin-Startpasswort: docker exec huggingface_mirror cat /xyz/state/admin-password"
    else
      port="$(grep -E '^[[:space:]]+- "[0-9]+:8080"' "${file}" | head -n1 | sed -E 's/.*"([0-9]+):8080".*/\1/' || true)"
      if [[ -n "${port}" ]]; then
        echo "  Lokal:   http://127.0.0.1:${port}/"
        echo "  Netz:    http://$(primary_lan_ip):${port}/"
      fi
    fi
  fi
}

parse_arguments() {
  local arg
  for arg in "$@"; do
    case "${arg}" in
      --dev) DEV_MODE="yes" ;;
      -h|--help)
        echo "Aufruf: ./ai_desktop_server_container.sh [--dev]"
        echo "--dev zeigt zusaetzlich 2D_to_3D_Studio und mesh4print an."
        exit 0
        ;;
      *) echo "Unbekannter Parameter: ${arg}" >&2; return 2 ;;
    esac
  done
  if [[ "${DEV_MODE}" == "yes" ]]; then
    PROJECTS+=(2D_to_3D_Studio mesh4print)
  fi
}

main() {
  parse_arguments "$@"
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
  if [[ "${DEV_MODE}" == "yes" ]]; then
    echo "Start: chmod +x ./ai_desktop_server_container.sh && ./ai_desktop_server_container.sh --dev"
  else
    echo "Start: chmod +x ./ai_desktop_server_container.sh && ./ai_desktop_server_container.sh"
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
