#!/bin/bash
# Local / manual smoke test: build new images without pushing or publishing.
set -euo pipefail
cd "$(dirname "$0")/.."

build_and_check() {
  local name="$1" branch="$2" check="$3"
  local image="diab-smoke-${name,,}"
  docker build --load \
    --build-arg "BRANCH=${branch}" \
    --tag "$image" \
    --file "docker/Dockerfile-${name}" .
  docker run --rm --entrypoint /bin/sh "$image" -c "${check}"
}

build_and_check goreplay 1.3.3 'test -x /usr/bin/gor'
build_and_check roadrunner v3.3.2 '/usr/bin/rr -v'
build_and_check syncthing v2.1.7 '/bin/syncthing --version'
build_and_check hexo v4.3.2 'hexo version'
build_and_check WebAI2API v0.7.0 'python --version && chromium --version'
docker run --rm -i --entrypoint python diab-smoke-webai2api < tests/webai_smoke.py
