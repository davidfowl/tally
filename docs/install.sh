#!/bin/bash
set -e

# Tally installer script
# Usage: curl -fsSL https://raw.githubusercontent.com/davidfowl/tally/main/install.sh | bash
# Usage: curl -fsSL https://raw.githubusercontent.com/davidfowl/tally/main/install.sh | bash -s -- --prerelease

REPO="davidfowl/tally"
INSTALL_DIR="${INSTALL_DIR:-$HOME/.local/bin}"
TMPDIR="${TMPDIR:-/tmp}"
PRERELEASE=false

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
NC='\033[0m' # No Color

info() { echo -e "${GREEN}==>${NC} $1"; }
warn() { echo -e "${YELLOW}warning:${NC} $1"; }
error() { echo -e "${RED}error:${NC} $1" >&2; exit 1; }

# Parse arguments
while [[ $# -gt 0 ]]; do
    case $1 in
        -p|--prerelease)
            PRERELEASE=true
            shift
            ;;
        *)
            shift
            ;;
    esac
done

# Detect OS
detect_os() {
    case "$(uname -s)" in
        Linux*)  echo "linux" ;;
        Darwin*) echo "macos" ;;
        *)       error "Unsupported OS: $(uname -s)" ;;
    esac
}

# Detect architecture
detect_arch() {
    case "$(uname -m)" in
        x86_64|amd64)  echo "amd64" ;;
        arm64|aarch64) echo "arm64" ;;
        *)             error "Unsupported architecture: $(uname -m)" ;;
    esac
}

# Get release version (latest stable or dev prerelease)
get_release_version() {
    if [ "$PRERELEASE" = true ]; then
        # Dev prerelease always uses 'dev' tag - no API call needed
        echo "dev"
    else
        # The latest release page redirects to .../releases/tag/<version>. The API would
        # work too, but it refuses after 60 requests an hour from the same network.
        local url
        url=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/${REPO}/releases/latest") || return 0
        if [[ "$url" == */releases/tag/* ]]; then
            echo "${url##*/}"
        fi
    fi
}

# Put the new binary in place, but only once it has proven that it runs
place_binary() {
    local new_binary="$1"
    local target="${INSTALL_DIR}/tally"
    local staged="${INSTALL_DIR}/.tally-new-$$"

    mkdir -p "$INSTALL_DIR"
    if [[ -d "$target" ]]; then
        error "${target} is a folder. Move it, or set INSTALL_DIR to install somewhere else."
    fi

    mv "$new_binary" "$staged"
    chmod +x "$staged"
    if ! "$staged" version; then
        rm -f "$staged"
        error "The downloaded tally doesn't run on this machine. Nothing was changed."
    fi

    if [[ -L "$target" ]]; then
        warn "Replacing the link ${target} (it pointed to $(readlink "$target"))"
    fi
    mv -f "$staged" "$target"
}

# Earlier versions installed to ~/.tally/bin. Remove that copy so there is only one
# tally. PATH lines in shell config files are left alone: they are harmless.
remove_old_install() {
    local old_dir="$HOME/.tally/bin"

    if [[ "$INSTALL_DIR" != "$HOME/.local/bin" || ! -f "${old_dir}/tally" ]]; then
        return 0
    fi
    # Same file through a symlinked folder: removing it would remove the new one
    if [[ "${old_dir}/tally" -ef "${INSTALL_DIR}/tally" ]]; then
        return 0
    fi

    if ! rm -f "${old_dir}/tally" "${old_dir}/tally.bak"; then
        warn "Could not remove the old copy at ${old_dir}/tally. Delete it yourself."
        return 0
    fi
    rmdir "$old_dir" "$HOME/.tally" 2>/dev/null || true
    info "Moved tally from ${old_dir} to ${INSTALL_DIR}"
    echo "If this terminal can't find tally, open a new one."
}

main() {
    if [ "$PRERELEASE" = true ]; then
        info "Installing tally (development build)..."
    else
        info "Installing tally..."
    fi

    OS=$(detect_os)
    ARCH=$(detect_arch)

    info "Detected: ${OS}-${ARCH}"

    # Get release version
    VERSION=$(get_release_version)
    if [ -z "$VERSION" ]; then
        if [ "$PRERELEASE" = true ]; then
            error "No development build found. Dev builds are created on each push to main."
        else
            error "Could not determine latest version. Check https://github.com/${REPO}/releases"
        fi
    fi
    if [ "$PRERELEASE" = true ]; then
        info "Development build: ${VERSION}"
    else
        info "Latest version: ${VERSION}"
    fi

    # Download URL
    FILENAME="tally-${OS}-${ARCH}.zip"
    URL="https://github.com/${REPO}/releases/download/${VERSION}/${FILENAME}"

    info "Downloading ${URL}..."

    DOWNLOAD_PATH="${TMPDIR}/tally-download-$$"
    mkdir -p "$DOWNLOAD_PATH"

    if ! curl -fsSL "$URL" -o "${DOWNLOAD_PATH}/${FILENAME}"; then
        error "Failed to download ${URL}"
    fi

    # Extract
    info "Extracting..."
    unzip -q "${DOWNLOAD_PATH}/${FILENAME}" -d "${DOWNLOAD_PATH}"

    # Install
    place_binary "${DOWNLOAD_PATH}/tally"

    # Cleanup
    rm -rf "$DOWNLOAD_PATH"

    info "Successfully installed tally!"

    # Add to PATH if not already there
    if [[ ":$PATH:" != *":${INSTALL_DIR}:"* ]]; then
        add_to_path
    fi

    remove_old_install
}

# Detect shell and add to appropriate config file
add_to_path() {
    # GitHub Actions: add to GITHUB_PATH
    if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
        echo "$INSTALL_DIR" >> "$GITHUB_PATH"
        info "Added to GITHUB_PATH for this workflow"
        return
    fi

    local shell_name
    shell_name=$(basename "${SHELL:-/bin/bash}")

    local config_file=""
    local path_line=""

    # Write $HOME rather than its value, so the line survives a moved home folder
    local dir="$INSTALL_DIR" prefix="" special='["\$`]'
    if [[ "$dir" == "$HOME"/* ]]; then
        prefix='$HOME'
        dir="${dir#"$HOME"}"
    fi
    # The line runs in every new shell: escape what is special in double quotes
    # (in fish a backtick isn't, and escaping it would keep the backslash)
    if [[ "$shell_name" == "fish" ]]; then
        special='["\$]'
    fi
    dir="${prefix}$(printf '%s' "$dir" | sed "s/${special}/\\\\&/g")"

    case "$shell_name" in
        bash)
            if [[ -f "$HOME/.bashrc" ]]; then
                config_file="$HOME/.bashrc"
            elif [[ -f "$HOME/.bash_profile" ]]; then
                config_file="$HOME/.bash_profile"
            else
                config_file="$HOME/.bashrc"
            fi
            path_line="export PATH=\"${dir}:\$PATH\""
            ;;
        zsh)
            config_file="${ZDOTDIR:-$HOME}/.zshrc"
            path_line="export PATH=\"${dir}:\$PATH\""
            ;;
        fish)
            config_file="${XDG_CONFIG_HOME:-$HOME/.config}/fish/config.fish"
            path_line="fish_add_path \"${dir}\""
            ;;
        *)
            # Fallback to .profile for other POSIX shells
            config_file="$HOME/.profile"
            path_line="export PATH=\"${dir}:\$PATH\""
            ;;
    esac

    # Create config file directory if needed
    mkdir -p "$(dirname "$config_file")"

    # Check if already added
    if [[ -f "$config_file" ]] && grep -qxF "$path_line" "$config_file" 2>/dev/null; then
        return
    fi

    # Add to config file
    echo "" >> "$config_file"
    echo "# Added by tally installer" >> "$config_file"
    echo "$path_line" >> "$config_file"

    info "Added tally to PATH in $config_file"
    echo ""
    echo "Restart your terminal or run:"
    echo "  source $config_file"
}

main "$@"
