#!/bin/bash

set -u

qt_ready=false
python_ready=false
qt_status=Missing
python_status=Missing

if pacman -Q qt6-location >/dev/null 2>&1 \
  && [[ -d /usr/lib/qt6/qml/QtLocation ]] \
  && [[ -d /usr/lib/qt6/qml/QtPositioning ]]; then
  qt_ready=true
  qt_status=Ready
fi

if command -v python >/dev/null 2>&1; then
  python_ready=true
  python_status=Ready
fi

ready=false
if "$qt_ready" && "$python_ready"; then ready=true; fi

cat <<JSON
{"schema":1,"ready":$ready,"checks":[{"id":"qt","label":"Qt map runtime","detail":"qt6-location","ready":$qt_ready,"status":"$qt_status"},{"id":"python","label":"Python runtime","detail":"python","ready":$python_ready,"status":"$python_status"}]}
JSON
