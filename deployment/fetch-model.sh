#!/bin/sh
set -eu

script_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
case "${1:-}" in
  gigaam)
    model=gigaam-v4
    source_url=https://cdn.chatwm.opensmodel.sberdevices.ru/GigaAM
    ;;
  whisper)
    model=whisper-small
    source_url=https://huggingface.co/Systran/faster-whisper-small/resolve/536b0662742c02347bc0e980a01041f333bce120
    ;;
  *) printf '%s\n' 'Usage: fetch-model.sh {gigaam|whisper} [base-model-directory]' >&2; exit 2 ;;
esac
models_dir=${2:-"$script_dir/../models"}
target="$models_dir/$model"
checksums="$script_dir/../code/$model.sha256"

verify() (
  cd -- "$1" || exit 1
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c "$checksums"
  else
    shasum -a 256 -c "$checksums"
  fi
)

if [ -d "$target" ] && verify "$target" >/dev/null 2>&1; then
  exit 0
fi
if [ -e "$target" ] || [ -L "$target" ]; then
  printf '%s\n' "Model files in $target failed verification. Move this directory aside or select another MODELS_HOST_DIR." >&2
  exit 1
fi

mkdir -p -- "$models_dir"
lock="$models_dir/.$model.lock"
if ! mkdir -- "$lock"; then
  printf '%s\n' "Model setup is locked at $lock. If no download is running, remove the empty lock directory and retry." >&2
  exit 1
fi

stage=
cleanup() {
  if [ -n "$stage" ]; then
    rm -rf -- "$stage"
  fi
  rmdir -- "$lock"
}
trap cleanup 0
trap 'exit 1' HUP INT TERM

# A preceding installer might have completed between the first check and acquiring the lock.
if [ -e "$target" ] || [ -L "$target" ]; then
  verify "$target"
  exit 0
fi

stage=$(mktemp -d "$models_dir/.$model.XXXXXX")
printf '%s\n' "Downloading checked assets for $model."
while read -r _digest file; do
  curl --fail --silent --show-error --location --retry 3 --connect-timeout 20 \
    --proto '=https' --proto-redir '=https' --output "$stage/$file" "$source_url/$file"
  chmod 644 "$stage/$file"
done < "$checksums"
verify "$stage"
chmod 755 "$stage"
mv -- "$stage" "$target"
stage=
