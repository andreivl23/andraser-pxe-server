#!/bin/bash
set -euo pipefail

checkout=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd -- "$checkout"
update_dir="$checkout/.pxe-update"
unit=andraser-pxe-update

write_status() {
    local pending
    pending=$(mktemp "$update_dir/.status.XXXXXXXX")
    printf '%s\n' "$*" >"$pending"
    chmod 0644 "$pending"
    mv -T -- "$pending" "$update_dir/status"
}

install_updater() {
    [[ $checkout =~ ^/[a-zA-Z0-9_./-]+$ && $(stat -c %u "$checkout") == 0 ]]
    [[ ! -L "$update_dir" && ! -L "$update_dir/requests" ]]
    install -d -o 0 -g 0 -m 0755 "$update_dir"
    install -d -o 65534 -g 65534 -m 0700 "$update_dir/requests"
    [[ -e "$update_dir/status" ]] || write_status idle

    cat >"/etc/systemd/system/$unit.service" <<EOF
[Unit]
Description=Apply requested andRaser PXE server updates
After=docker.service network-online.target
Requires=docker.service

[Service]
Type=oneshot
WorkingDirectory=$checkout
ExecStart=/bin/bash $checkout/scripts/update-server.sh run
TimeoutStartSec=45min
EOF

    cat >"/etc/systemd/system/$unit.timer" <<EOF
[Unit]
Description=Check for an andRaser PXE server update request

[Timer]
OnBootSec=5s
OnUnitInactiveSec=10s
AccuracySec=1s

[Install]
WantedBy=timers.target
EOF
    systemctl daemon-reload
    systemctl enable --now "$unit.timer"
}

apply_update() {
    local request="$update_dir/requests/update"
    touch "$update_dir/heartbeat"
    if [[ ! -e "$request" ]]; then
        local state
        read -r state _ <"$update_dir/status"
        case "$state" in
            checking|building|applying) write_status failed interrupted ;;
        esac
        return
    fi

    write_status checking
    rm -f -- "$request"

    stage=
    applying=false
    images_saved=false
    builder_running=false
    trap finish_update EXIT
    [[ $(git branch --show-current) == main ]]
    [[ -z $(git status --porcelain) ]]
    case "$(git remote get-url origin)" in
        https://github.com/andreivl23/andraser-pxe-server.git|git@github.com:andreivl23/andraser-pxe-server.git) ;;
        *) echo "Unexpected PXE update origin." >&2; return 1 ;;
    esac
    git fetch --no-tags origin refs/heads/main
    local previous revision
    previous=$(git rev-parse HEAD)
    revision=$(git rev-parse 'FETCH_HEAD^{commit}')
    git merge-base --is-ancestor "$previous" "$revision"
    if [[ $previous == "$revision" ]]; then
        write_status current "${revision:0:12}"
        return
    fi

    local admin_id project running
    admin_id=$(docker compose --profile admin ps -q admin)
    project=$(docker inspect "$admin_id" --format '{{index .Config.Labels "com.docker.compose.project"}}')
    old_compose=(docker compose -p "$project" --profile '*')
    running=$("${old_compose[@]}" ps --status running --services)
    services=(http dhcp admin)
    if grep -qx builder <<<"$running"; then
        services+=(builder)
        builder_running=true
    fi
    if grep -qx worker <<<"$running"; then
        services+=(worker)
    fi
    if grep -qx workflows <<<"$running"; then
        services+=(workflows workflow-runner)
    fi
    "${old_compose[@]}" exec -T admin python3 -c \
        'from web import builds; job = builds.status(); raise SystemExit(bool(job and job["state"] in builds.PENDING))'

    stage=$(mktemp -d /var/tmp/andraser-pxe-update.XXXXXXXX)
    git worktree add --detach "$stage" "$revision"
    local candidate=(docker compose --project-directory "$stage" --env-file "$checkout/.env"
        -p "$project" --profile '*' -f "$stage/compose.yaml")
    local deployment=(docker compose --project-directory "$checkout" --env-file "$checkout/.env"
        -p "$project" --profile '*' -f "$stage/compose.yaml")
    "${deployment[@]}" config --quiet
    docker tag andraser-pxe:local andraser-pxe:updater-previous
    if "$builder_running"; then
        docker tag andraser-pxe-builder:local andraser-pxe-builder:updater-previous
    fi

    images_saved=true
    write_status building "${revision:0:12}"
    "${candidate[@]}" build "${services[@]}"
    write_status applying "${revision:0:12}"
    applying=true
    "${deployment[@]}" up -d --no-build --pull never --wait --wait-timeout 60 "${services[@]}"
    git merge --ff-only "$revision"
    applying=false
    write_status updated "${revision:0:12}"
}

finish_update() {
    local code=$?
    trap - EXIT
    set +e
    if ((code)); then
        if "$images_saved"; then
            docker tag andraser-pxe:updater-previous andraser-pxe:local
            if "$builder_running"; then
                docker tag andraser-pxe-builder:updater-previous andraser-pxe-builder:local
            fi
        fi
        if "$applying" && ! "${old_compose[@]}" up -d --no-build --pull never --wait --wait-timeout 60 "${services[@]}"; then
            write_status failed rollback
        else
            write_status failed
        fi
    fi
    if [[ -n $stage ]]; then
        git worktree remove "$stage"
    fi
    touch "$update_dir/heartbeat"
    exit "$code"
}

if ((EUID != 0)); then
    echo "Run the host updater as root." >&2
    exit 1
fi

case "${1:-}" in
    install) install_updater ;;
    run) apply_update ;;
    *) echo "Usage: bash scripts/update-server.sh install" >&2; exit 2 ;;
esac
