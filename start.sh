#!/bin/bash
set -eu
umask 077
. ./.env
exec .venv/bin/uvicorn app:app --host 0.0.0.0 --port 8765
