#!/bin/sh
# Backs up once a day: everything once a week, otherwise what changed since then.
# Runs beside the main database and shares its files and its socket.
set -u

last_backup() {
    # When the newest backup of this kind (default: any) was finished, or nothing.
    pgbackrest --stanza=main info --output=json |
        grep -oE "\"stop\":[0-9]+},\"type\":\"${1:-[a-z]+}\"" | tail -1 | grep -oE '[0-9]+'
}

report() {
    [ -n "$last" ] || return 0
    # A missing backup has to wake someone, so its age is one of the numbers that alerts watch.
    curl --silent --show-error --max-time 5 --output /dev/null \
        --json "{\"resourceMetrics\": [{
            \"resource\": {\"attributes\": [
                {\"key\": \"service.name\", \"value\": {\"stringValue\": \"backup\"}}]},
            \"scopeMetrics\": [{\"metrics\": [{
                \"name\": \"barter.backup.age\", \"unit\": \"s\",
                \"gauge\": {\"dataPoints\": [{
                    \"asDouble\": $(($(date +%s) - last)),
                    \"timeUnixNano\": \"$(date +%s)000000000\"}]}}]}]}]}" \
        http://collector:4318/v1/metrics
}

until pgbackrest --stanza=main stanza-create; do sleep 10; done
try_after=0
while true; do
    last=$(last_backup)
    now=$(date +%s)
    if [ $((now - ${last:-0})) -ge 86400 ] && [ "$now" -ge "$try_after" ]; then
        kind="diff"
        last_full=$(last_backup full)
        [ $((now - ${last_full:-0})) -ge 604800 ] && kind="full"
        pgbackrest --stanza=main --type="$kind" backup || try_after=$((now + 600))
        last=$(last_backup)
    fi
    report
    sleep 60 &
    wait $!
done
