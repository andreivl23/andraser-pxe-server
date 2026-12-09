#!/bin/bash
set -euo pipefail

workflow=${1:?Usage: bash run-workflow.sh WORKFLOW EVENT_JSON_FILE_OR_UUID}
report=${2:?Supply a report file or the UUID returned by the collector}
server=${PXE_COLLECTOR_SERVER:-$(awk '{
    for (i=1; i<=NF; i++) if ($i ~ /^fetch=http:\/\//) {
        split($i, url, "/")
        print "http://" url[3]
        exit
    }
}' /proc/cmdline)}
: "${server:?Set PXE_COLLECTOR_SERVER to the PXE server origin}"
[[ $workflow =~ ^[a-z][a-z0-9_-]{0,63}$ ]] || exit 2
http_request() {
    local method=$1 body=$2 url=$3
    shift 3
    local -a arguments=("$@")
    if command -v curl >/dev/null 2>&1; then
        case $method in
            file) arguments+=(--data-binary "@$body") ;;
            post) arguments+=(--data "$body") ;;
        esac
        curl -fsS --max-time 10 "${arguments[@]}" "$url"
    else
        local -a wget=(busybox wget)
        if command -v wget >/dev/null 2>&1; then
            wget=(wget --tries=1)
        fi
        case $method in
            file) arguments+=(--post-file "$body") ;;
            post) arguments+=(--post-data "$body") ;;
        esac
        timeout 10 "${wget[@]}" -qO- "${arguments[@]}" "$url"
    fi
}

if [[ -f $report ]]; then
    receipt=$(http_request file "$report" "${server%/}/api/v1/events" \
        --header 'Content-Type: application/json')
    event_id=$(jq -er .event_id <<<"$receipt")
else
    event_id=$report
fi

run_key=$(tr -d '-' < /proc/sys/kernel/random/uuid)$(tr -d '-' < /proc/sys/kernel/random/uuid)
api="${server%/}/api/v1/workflows"

request() {
    http_request "$@" --header "Authorization: Bearer $run_key"
}

run=$(request post "$(jq -cn --arg id "$event_id" '{event_id:$id}')" "$api/$workflow/runs" \
    --header 'Content-Type: application/json')
run_url="$api/runs/$(jq -er .id <<<"$run")"
echo "Checking workflow run $(jq -r .id <<<"$run")"
prompted=false
for (( poll=0; poll<600; poll++ )); do
    state=$(jq -er .state <<<"$run")
    case $state in
        waiting)
            if [[ $prompted == false ]]; then
                jq -r '.output.summary' <<<"$run"
                jq '.output.proposal' <<<"$run"
                prompted=true
                echo "Apply [a], skip [s], or wait for the admin UI [Enter]?"
                read -r choice || choice=
                case $choice in
                    a|A)
                        echo "Enter the workflow operator token, or leave empty to wait for the admin UI."
                        read -rs token || token=
                        echo
                        if [[ -n $token ]]; then
                            request post '{"decision":"apply"}' "$run_url/response" \
                                --header "X-Workflow-Operator: $token" --header 'Content-Type: application/json' >/dev/null ||
                                echo "Apply request failed. Check the run status in the admin UI." >&2
                        fi
                        unset token
                        ;;
                    s|S)
                        request post '{"decision":"skip"}' "$run_url/response" \
                            --header 'Content-Type: application/json' >/dev/null ||
                            echo "Skip request failed. Check the run status in the admin UI." >&2
                        ;;
                esac
            fi
            ;;
        queued|planning|approved|applying) ;;
        *)
            jq -r '.state, (.output.summary // empty), (.output.message // empty)' <<<"$run"
            case $state in completed|applied|skipped) exit 0 ;; *) exit 1 ;; esac
            ;;
    esac
    sleep 2
    run=$(request get "" "$run_url")
done
echo "Stopped polling. See recent workflow runs in the admin UI." >&2
exit 1
