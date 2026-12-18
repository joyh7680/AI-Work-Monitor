#!/bin/bash
# AI 작업 현황 Mac 설치 스크립트. 다시 실행하면 최신 버전으로 업데이트합니다.
#   curl -fsSL <이 파일 주소> | bash
# 환경 변수
#   AIWM_VERSION=v1.2.0-beta.1  특정 버전 설치(기본: 시험판을 포함한 최신 릴리스)
#   AIWM_ZIP=경로 또는 주소       내려받는 대신 이 ZIP 사용
#   AIWM_APP_DIR=폴더            설치할 폴더(기본: /Applications, 쓸 수 없으면 ~/Applications)
#   AIWM_NO_LAUNCH=1            설치 후 앱을 열지 않음
set -euo pipefail

REPO="joyh7680/AI-Work-Monitor"
ASSET="AI-Work-Monitor-macOS.zip"
APP_NAME="AI Work Monitor.app"

say() { printf '%s\n' "$*"; }
fail() { printf '오류: %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "이 스크립트는 macOS 전용입니다. Windows에서는 install.ps1을 사용하세요."

# 1. Python 3.11 이상과 Tkinter 확인(앱 실행기와 같은 순서로 찾습니다)
python_ok=""
python_old=""
for py in /opt/homebrew/bin/python3 /usr/local/bin/python3 \
          /opt/homebrew/bin/python3.1[1-9] /usr/local/bin/python3.1[1-9] \
          /Library/Frameworks/Python.framework/Versions/3.*/bin/python3; do
    [ -x "$py" ] || continue
    if "$py" -E -s -B -c 'import sys, tkinter; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        python_ok="$py"; break
    fi
    ver=$("$py" -E -s -B -c 'import sys; print("%d.%d" % sys.version_info[:2]) if sys.version_info >= (3, 11) else None' 2>/dev/null || true)
    [ -n "$ver" ] && [ "$ver" != "None" ] && [ -z "$python_old" ] && python_old="$ver"
done
if [ -z "$python_ok" ]; then
    if [ -n "$python_old" ]; then
        fail "Python $python_old에 Tkinter가 없습니다. 'brew install python-tk@$python_old'를 실행한 뒤 다시 설치하세요."
    fi
    fail "Python 3.11 이상이 필요합니다. 'brew install python python-tk'를 실행하거나 https://www.python.org/downloads/macos/ 에서 설치한 뒤 다시 실행하세요."
fi
say "Python 확인: $python_ok"

# 2. 설치할 릴리스 정하기
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
if [ -n "${AIWM_ZIP:-}" ]; then
    url="$AIWM_ZIP"
else
    tag="${AIWM_VERSION:-}"
    if [ -z "$tag" ]; then
        # releases/latest는 시험판을 건너뛰므로 목록의 첫 릴리스를 씁니다.
        tag=$(curl -fsSL "https://api.github.com/repos/$REPO/releases?per_page=1" \
              | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n 1)
        [ -n "$tag" ] || fail "최신 릴리스를 찾지 못했습니다. 인터넷 연결을 확인하세요."
    fi
    url="https://github.com/$REPO/releases/download/$tag/$ASSET"
    say "설치할 버전: $tag"
fi

# 3. 내려받아 풀기(curl로 받은 파일에는 격리 속성이 붙지 않아 Gatekeeper 경고가 나오지 않습니다)
case "$url" in
    http://*|https://*|file://*) curl -fL --progress-bar "$url" -o "$tmp/app.zip" || fail "내려받지 못했습니다: $url" ;;
    *) cp "$url" "$tmp/app.zip" ;;
esac
ditto -x -k "$tmp/app.zip" "$tmp/unpacked"
[ -d "$tmp/unpacked/$APP_NAME" ] || fail "ZIP 안에 $APP_NAME이 없습니다."

# 4. 설치 폴더 정하기
dir="${AIWM_APP_DIR:-}"
if [ -z "$dir" ]; then
    if [ -w /Applications ]; then dir=/Applications; else dir="$HOME/Applications"; fi
fi
mkdir -p "$dir"
app="$dir/$APP_NAME"

# 5. 실행 중인 같은 앱을 닫고 바꾸기
running=""
if pgrep -f "$app/Contents/Resources/dashboard.pyw" >/dev/null 2>&1; then
    running=1
    say "실행 중인 앱을 닫습니다."
    pkill -f "$app/Contents/Resources/dashboard.pyw" || true
    sleep 1
fi
rm -rf "$app"
ditto "$tmp/unpacked/$APP_NAME" "$app"
xattr -dr com.apple.quarantine "$app" 2>/dev/null || true
say "설치 완료: $app"

# 6. 안내와 실행
say ""
say "Claude Code 상태를 정확하게 보려면 앱 왼쪽 위의 'AI 작업' 제목을 누르고 'Claude Code 훅 연결하기'를 선택하세요."
say "업데이트할 때는 같은 명령을 다시 실행하세요."
if [ -z "${AIWM_NO_LAUNCH:-}" ]; then
    open "$app"
elif [ -n "$running" ]; then
    say "앱이 실행 중이었습니다. 다시 열려면 '$app'을 실행하세요."
fi
