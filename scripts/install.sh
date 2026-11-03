#!/bin/sh
# Install TaskWeave into its own virtual environment, check it, and open the control center.
#
# A thin shim: it finds a Python 3.10+ and runs taskweave_install.py, which must sit next to this
# file. On Windows, install.cmd is the double-click wrapper. Options are passed through:
#
#   sh install.sh                             use the one TaskWeave wheel in this folder, or download
#                                             the latest release from the public releases page
#   sh install.sh --wheel ./taskweave_mcp-0.2.0-py3-none-any.whl
#   sh install.sh --tag v0.2.0 --root ~/taskweave --workspace ~/work --profile taskweave --no-open
#   sh install.sh --accept-eula               accept the licence agreement without being asked
#   sh install.sh --no-send-report            never send the anonymous install report (and do not ask)
#
# No Python 3.10+? It downloads Astral's uv (pinned by version and SHA-256, from PyPI) into the install
# folder, and uv installs a private Python 3.12 there. Nothing outside that folder changes.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
module="$here/taskweave_install.py"
if [ ! -f "$module" ]; then
    echo "taskweave_install.py must be in the same folder as this script ($here). Download both files from the release." >&2
    exit 1
fi

for candidate in python3.13 python3.12 python3.11 python3.10 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        # -I: ignore the current folder and PYTHONPATH.
        exec "$candidate" -I "$module" "$@"
    fi
done

# ---- no Python 3.10+: a private one through uv (values kept equal to taskweave_install.py UV_WHEELS)
UV_VERSION="0.13.4"
PYTHON_VERSION="3.12"

uv_wheel() {
    case "$(uname -s)/$(uname -m)" in
        Darwin/arm64) echo "https://files.pythonhosted.org/packages/26/44/5a8733dd1b2e8d6f9cffd1ff6428a3e11dcc7e146a7657e32cfb8d9fb4a4/uv-0.13.4-py3-none-macosx_11_0_arm64.whl 95f4eb2b991b53b50ec2b18ab612fca8ba1e7a75a47af0331fb8bcd21da3eb03" ;;
        Darwin/x86_64) echo "https://files.pythonhosted.org/packages/21/f2/0cb77a1ae43959772f8f7873eb1f4061907fbb1694ce55c79b231f639b1d/uv-0.13.4-py3-none-macosx_10_12_x86_64.whl b4bbacea78c9db136cd2ec3147cbfd9ed910b4db5e1877109bd74d0e73bb2eaf" ;;
        Linux/x86_64 | Linux/amd64) echo "https://files.pythonhosted.org/packages/4b/a1/de02c0913726728eca56ee258875cbba9c7b0572c63f494fd9f55c7852e3/uv-0.13.4-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl 05e4332791b4d55b6dde8695b7fa6079b26991519f44760887c5dfbd5ca4fe53" ;;
        Linux/aarch64 | Linux/arm64) echo "https://files.pythonhosted.org/packages/f8/39/be14f051bf34a1822d634819890a2d0cba3b69101e633fb7b9f54d7b4020/uv-0.13.4-py3-none-manylinux_2_17_aarch64.manylinux2014_aarch64.musllinux_1_1_aarch64.whl e90ab42825587821096cb0d071e387468da38cfa22818c91f9c0b3c0453048e8" ;;
        *) return 1 ;;
    esac
}

no_python() {
    echo "Python 3.10 or newer was not found, and a private Python could not be installed: $1" >&2
    echo "Install Python from https://www.python.org/downloads/ (macOS: https://www.python.org/downloads/macos/), then run this script again." >&2
    exit 1
}

root="$HOME/taskweave"
previous=""
for arg in "$@"; do
    case "$previous" in --root) root="$arg" ;; esac
    case "$arg" in --root=*) root="${arg#--root=}" ;; esac
    previous="$arg"
done

wheel_info=$(uv_wheel) || no_python "this system ($(uname -s) $(uname -m)) has no pinned uv build"
url=${wheel_info%% *}
expected=${wheel_info##* }
# For a mirror or a test only: both must be set together, and the checksum is still checked.
if [ -n "${TASKWEAVE_UV_WHEEL_URL:-}" ] || [ -n "${TASKWEAVE_UV_WHEEL_SHA256:-}" ]; then
    if [ -z "${TASKWEAVE_UV_WHEEL_URL:-}" ] || [ -z "${TASKWEAVE_UV_WHEEL_SHA256:-}" ]; then
        no_python "TASKWEAVE_UV_WHEEL_URL and TASKWEAVE_UV_WHEEL_SHA256 must be set together"
    fi
    url=$TASKWEAVE_UV_WHEEL_URL
    expected=$TASKWEAVE_UV_WHEEL_SHA256
fi

uv="$root/uv/uv"
if [ ! -x "$uv" ]; then
    mkdir -p "$root/uv"
    wheel="$root/uv/uv-$UV_VERSION.whl"
    echo "==> Python 3.10 or newer was not found. Downloading uv $UV_VERSION to install a private Python $PYTHON_VERSION for TaskWeave"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL -o "$wheel" "$url" || no_python "the uv download failed"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O "$wheel" "$url" || no_python "the uv download failed"
    else
        no_python "neither curl nor wget is installed"
    fi
    if command -v sha256sum >/dev/null 2>&1; then
        actual=$(sha256sum "$wheel" | cut -d ' ' -f 1)
    elif command -v shasum >/dev/null 2>&1; then
        actual=$(shasum -a 256 "$wheel" | cut -d ' ' -f 1)
    else
        rm -f "$wheel"
        no_python "neither sha256sum nor shasum is installed to check the download"
    fi
    if [ "$actual" != "$expected" ]; then
        rm -f "$wheel"
        no_python "the uv download does not match its pinned SHA-256 (expected $expected, found $actual); nothing was installed"
    fi
    command -v unzip >/dev/null 2>&1 || { rm -f "$wheel"; no_python "unzip is not installed"; }
    unzip -p "$wheel" "uv-$UV_VERSION.data/scripts/uv" >"$uv.tmp" || { rm -f "$wheel" "$uv.tmp"; no_python "uv was not found in the download"; }
    chmod 755 "$uv.tmp"
    mv "$uv.tmp" "$uv"
    rm -f "$wheel"
fi

UV_PYTHON_INSTALL_DIR="$root/python"
UV_CACHE_DIR="$root/uv-cache"
UV_NO_CONFIG=1
export UV_PYTHON_INSTALL_DIR UV_CACHE_DIR UV_NO_CONFIG
"$uv" python install "$PYTHON_VERSION" --no-bin || no_python "uv could not install Python $PYTHON_VERSION"
python=$("$uv" python find "$PYTHON_VERSION" --managed-python) || no_python "uv installed Python $PYTHON_VERSION but could not find it"
exec "$python" -I "$module" "$@" --bootstrapped-uv "$uv" --bootstrapped-python-dir "$UV_PYTHON_INSTALL_DIR"
