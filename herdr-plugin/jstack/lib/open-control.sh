#!/usr/bin/env bash
exec "${HERDR_BIN_PATH:-herdr}" plugin pane open --plugin local.jstack --entrypoint control
