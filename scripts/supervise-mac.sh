# Sourced by start.sh only under launchd. Keep the original parent alive so
# launchd can clean up the process group on bootout or supervisor failure.
# Bash 3.2 indexed arrays: reader, engine, worker. An empty reader is external.
pids=("$SERVER_PID" "$AGENT_PID" "$WORKER_PID")
ports=(8765 8766 '')
names=(reader api worker)
misses=(0 0 0)
delay=(5 5 5)
retry=(0 0 0)
next_probe=(0 0 0)
started=("$SECONDS" "$SECONDS" "$SECONDS")

is_child() {
  [ "$(ps -p "$1" -o ppid= 2>/dev/null | tr -d ' ')" = "$$" ]
}

probe() {
  case "$1" in
    # A missing path avoids rendering the full library. Any HTTP response
    # proves liveness, including the expected 404.
    0) local_curl -s --max-time 3 http://127.0.0.1:8765/.margin-liveness -o /dev/null ;;
    1) engine_ready ;;
    2) return 0 ;;
  esac
}

restart_child() {
  local i="$1" pid
  case "$i" in
    0) nohup python3 server.py >> "$LOG_DIR/server.log" 2>&1 & ;;
    1) nohup python3 -m uvicorn agent_api:app --host 127.0.0.1 --port 8766 >> "$LOG_DIR/agent_api.log" 2>&1 & ;;
    2) nohup python3 worker.py >> "$LOG_DIR/worker.log" 2>&1 & ;;
  esac
  pid=$!
  pids[i]=$pid
  if [ "$i" = 2 ]; then
    printf '%s\n' "$pid" > "$WORKER_PID_FILE.new.$$" && mv "$WORKER_PID_FILE.new.$$" "$WORKER_PID_FILE" || exit 1
  fi
  echo "$(date) restarted ${names[i]} pid=$pid"
  next_probe[i]=0
  started[i]=$SECONDS
  retry[i]=0
  misses[i]=0
}

while sleep 5; do
  for i in 0 1 2; do
    pid=${pids[i]}
    [ -n "$pid" ] || continue
    if is_child "$pid"; then
      # A stopped worker can be resumed without starting a duplicate job.
      if [[ "$(ps -p "$pid" -o state=)" = T* ]]; then
        kill -CONT "$pid" 2>/dev/null
      fi
      [ "$i" = 2 ] || [ $((SECONDS - started[i])) -ge 15 ] || continue
      [ "$SECONDS" -ge "${next_probe[i]}" ] || continue
      next_probe[i]=$((SECONDS + 15))
      if probe "$i"; then
        misses[i]=0
        if [ $((SECONDS - started[i])) -ge 120 ]; then delay[i]=5; fi
      else
        misses[i]=$((misses[i]+1))
        if [ "${misses[i]}" -ge 3 ] && is_child "$pid"; then
          echo "$(date) ${names[i]} failed ${misses[i]} probes" >&2
          if [ "${misses[i]}" -ge 5 ]; then kill -KILL "$pid"; else kill -TERM "$pid"; fi
        fi
      fi
      continue
    fi
    # A failed ps lookup alone is insufficient evidence of death.
    kill -0 "$pid" 2>/dev/null && continue
    if [ "${retry[i]}" = 0 ]; then
      wait "$pid" 2>/dev/null
      retry[i]=$((SECONDS + delay[i]))
      delay[i]=$((delay[i] < 60 ? delay[i]*2 : 60))
      echo "$(date) ${names[i]} exited, retry scheduled" >&2
    fi
    [ "$SECONDS" -ge "${retry[i]}" ] || continue
    # Never displace a replacement listener or another installation's worker.
    if [ "$i" = 2 ]; then
      [ "$(cat "$WORKER_PID_FILE" 2>/dev/null)" = "$pid" ] || continue
    elif [ -n "$(listener "${ports[i]}")" ]; then
      continue
    fi
    restart_child "$i"
  done
done
