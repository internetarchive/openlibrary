#!/bin/bash

# Colors for what needs attention. Decided once, here: inside $(green ...) the output
# is a pipe, not the terminal. Plain when output isn't a terminal (e.g. piped into tee)
# or NO_COLOR is set.
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    red() { printf '\033[31m%s\033[0m' "$*"; }
    yellow() { printf '\033[33m%s\033[0m' "$*"; }
    green() { printf '\033[32m%s\033[0m' "$*"; }
    bold() { printf '\033[1m%s\033[0m' "$*"; }
else
    red() { printf '%s' "$*"; }
    yellow() { printf '%s' "$*"; }
    green() { printf '%s' "$*"; }
    bold() { printf '%s' "$*"; }
fi

# The same for stderr, decided when printed: $(...) captures stdout, not stderr.
stderr_red() {
    if [ -t 2 ] && [ -z "${NO_COLOR:-}" ]; then
        printf '\033[31m%s\033[0m' "$*"
    else
        printf '%s' "$*"
    fi
}

# Background jobs are stopped, and their output removed, on any exit: background jobs in
# a script ignore Ctrl-C and would keep running. An EXIT trap, since some failures
# `exit 1` without going through clean_exit. `jobs -p` lists only jobs still running.
JOB_OUTPUT_DIR=$(mktemp -d)

stop_background_jobs() {
    kill $(jobs -p) 2>/dev/null || true
    rm -rf "$JOB_OUTPUT_DIR"
}

trap stop_background_jobs EXIT

# Reuse one connection per server for 5 minutes: every ssh goes through IA's ssh gateway,
# so each new connection costs two handshakes. ssh fails if the socket's path is 104
# bytes or longer. Exported for restart_servers.sh and are_servers_in_sync.sh.
# Skipped on MSYS2/Cygwin (e.g. Git Bash), whose ssh can't pass file descriptors over the
# control socket, so every multiplexed session fails with "failed to receive fd 0 from client".
case "$OSTYPE" in
    msys* | cygwin*) ;;
    *)
        ssh() { command ssh -o ControlMaster=auto -o "ControlPath=$HOME/.ssh/ol-deploy-%C" -o ControlPersist=5m "$@"; }
        export -f ssh
        ;;
esac

clean_exit() {
    if [ -d "$DEPLOY_DIR" ]; then
        cleanup "$DEPLOY_DIR"
    fi
    exit 1
}

handle_error() {
    echo -e "\n\n$(stderr_red ERR)" >&2
    clean_exit
}

handle_exit() {
    echo -e "\n\n$(stderr_red SIGINT)" >&2
    clean_exit
}

trap 'handle_error' ERR
trap 'handle_exit' SIGINT
set -e

# See https://docs.openlibrary.org/advanced/deployment-scratchpad.html
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="/tmp/openlibrary_deploy"

mkdir -p $DEPLOY_DIR

WEB_HOSTNAMES="ol-web0 ol-web2 ol-web3"
# Note: ol-solr0 and ol-solr2 are currently excluded due to a version
# upgrade pending full reindex
ALL_HOSTNAMES="ol-home0 ol-covers1 ol-www1 $WEB_HOSTNAMES"
SERVER_SUFFIX=${SERVER_SUFFIX:-".us.archive.org"}

# `deploy.sh auto`, or AUTO=1: run the wizard unattended. Every question takes its
# default, the Slack announcements are skipped, and anything that would wait for someone
# to fix a problem ends the deploy instead. Exported so it survives the wizard restarting
# itself after a pull, and reaches deploy_k8s.py.
if [ "${1:-}" == "auto" ]; then
    AUTO=1
fi
export AUTO=${AUTO:-""}
KILL_CRON=${KILL_CRON:-""}
SKIP_NGINX_CHECK=${SKIP_NGINX_CHECK:-""}
# Set by check_nginx_config when the gate is skipped, so the end-of-deploy
# summary can say so too; see the comment on SKIP_NGINX_CHECK there.
NGINX_CHECK_SKIPPED=0
# Set when the wizard's pre-flight checks pass, so the olsystem step it runs a minute
# later skips them. The openlibrary step, after the olbase build, checks again.
PREFLIGHT_PASSED=""
# The openlibrary commit this deploy ships: its code, and the olbase image built from it,
# openlibrary/olbase:<first 12 characters>. Set once, by resolve_deploy_sha, so a merge
# during the deploy doesn't change what it ships.
DEPLOY_SHA=${DEPLOY_SHA:-""}
# The digest of openlibrary/olbase:<DEPLOY_SHA's first 12 characters>; see fetch_olbase_digest.
OLBASE_DIGEST=""
# GET <path> from GitHub's API. Through gh when it's logged in: without it, GitHub allows
# 60 requests an hour per IP, which a shared office IP can run out of.
github_api() {
    local response
    if response=$(gh api "$1" 2>/dev/null); then
        echo "$response"
    else
        curl -s "https://api.github.com/$1"
    fi
}

LATEST_TAG=$(github_api repos/internetarchive/openlibrary/releases/latest | jq -r '.tag_name // empty')
# Convert "deploy-2026-05-19-at-19-10" to "2026-05-19T19:10" (replace "-at-" with "T" and the final "-" in the time with ":")
LATEST_TAG_TIMESTAMP=$(echo "$LATEST_TAG" | sed 's/^deploy-//; s/-at-/T/; s/-\([0-9][0-9]\)$/:\1/')
RELEASE_DIFF_URL="https://github.com/internetarchive/openlibrary/compare/$LATEST_TAG...master"
RELEASE_MERGED_PRS_URL="https://github.com/internetarchive/openlibrary/pulls?q=is%3Apr++is%3Amerged+merged%3A$LATEST_TAG_TIMESTAMP..$(date -u +%Y-%m-%dT%H:%M)"
DEPLOY_TAG="deploy-$(date -u +%Y-%m-%d-at-%H-%M)"

# Install GNU parallel if not there
# Check is GNU-specific because some hosts had something else called parallel installed
# [[ $(parallel --version 2>/dev/null) = GNU* ]] || sudo apt-get -y --no-install-recommends install parallel

# Check if jq is installed
if ! command -v jq &> /dev/null; then
    echo "jq is not installed. Please follow the instructions on https://jqlang.github.io/jq/download/ to install it."
    exit 1
fi

cleanup() {
    TMP_DIR=$1
    echo ""
    echo "Cleaning up"
    rm -rf $TMP_DIR
}

# Where the deploy announcements go: channels in the "archive" Slack workspace, which
# slack_message opens in the Slack app on 1, 2, 3...
SLACK_TEAM=T03ST9K7K
SLACK_CHANNEL_NAMES=(openlibrary-g openlibrary open-librarians-g)
SLACK_CHANNEL_IDS=(C0ETZV72L C075DJ6G1 C0119PRDV46)

# Put $1 on the clipboard with whatever this machine has. Returns 1 if there was no
# clipboard tool and it asked the terminal to copy instead, which may not have worked.
copy_to_clipboard() {
    local tool
    for tool in pbcopy wl-copy "xclip -selection clipboard" "xsel --clipboard --input" clip.exe; do
        if command -v "${tool%% *}" >/dev/null 2>&1 && printf '%s' "$1" | $tool 2>/dev/null; then
            return 0
        fi
    done
    # OSC 52: iTerm2, kitty, WezTerm, Windows Terminal and others support it, also over
    # SSH; macOS Terminal.app doesn't.
    printf '\033]52;c;%s\a' "$(printf '%s' "$1" | base64 | tr -d '\n')"
    return 1
}

# Open Slack channel <id> in the Slack app (macOS `open`, Linux `xdg-open`).
open_slack_channel() {
    local url="slack://channel?team=$SLACK_TEAM&id=$1" opener
    for opener in open xdg-open; do
        if command -v "$opener" >/dev/null 2>&1 && "$opener" "$url" >/dev/null 2>&1; then
            return 0
        fi
    done
    return 1
}

# Show a message to paste into Slack, set apart so it's clear what to copy, under a
# checklist: c copies it, 1, 2, 3... open each channel in the Slack app, and each gets a
# ✓ once done. Returns on Enter. On a terminal the checklist updates in place.
slack_message() {
    local heading=$1 message=$2 key i line note copied="" opened=()
    local hint="  Press c, then 1-${#SLACK_CHANNEL_NAMES[@]} to open each channel and paste. Press Enter once it's posted everywhere."
    if [ -n "$AUTO" ]; then
        echo "[Info] Not announcing (auto): ${heading#\[Now\] }"
        return
    fi
    if [ -t 1 ]; then
        # Two blank lines at the end: the checklist and hint, redrawn below.
        printf '\033[1m%s\033[0m\n\n\033[1;36m%s\033[0m\n\n\n\n' "$heading" "$message"
    else
        printf '%s\n\n%s\n\n' "$heading" "$message"
    fi
    note=$hint
    while true; do
        line="  $(bold c) copy message${copied:+ $(green ✓)}"
        for i in "${!SLACK_CHANNEL_NAMES[@]}"; do
            line+="   $(bold $((i + 1))) #${SLACK_CHANNEL_NAMES[$i]}${opened[$i]:+ $(green ✓)}"
        done
        if [ -t 1 ]; then
            printf '\033[2A\r\033[K%s\n\033[K\033[2m%s\033[0m' "$line" "$note"
        else
            printf '%s\n%s\n' "$line" "$note"
        fi
        read -r -s -n 1 key || key=""  # no more input: same as Enter
        note=$hint
        if [[ "$key" =~ ^[Cc]$ ]]; then
            copied=1
            if ! copy_to_clipboard "$message"; then
                note="  Asked your terminal to copy it; if pasting doesn't work, select the message and copy it."
            fi
        elif [[ "$key" =~ ^[1-9]$ ]] && [ "$key" -le "${#SLACK_CHANNEL_NAMES[@]}" ]; then
            i=$((key - 1))
            if open_slack_channel "${SLACK_CHANNEL_IDS[$i]}"; then
                opened[$i]=1
            else
                note="  Couldn't open Slack here; go to #${SLACK_CHANNEL_NAMES[$i]} yourself."
            fi
        elif [ -z "$key" ]; then
            if [ -t 1 ]; then
                printf '\n'
            fi
            break
        fi
        if [ -t 1 ]; then
            printf '\n'  # the redraw starts two lines up from a fresh line
        fi
    done
}

# Throw away keys pressed during a long wait, so they can't answer the next question.
discard_typeahead() {
    [ -t 0 ] && python3 -c 'import sys, termios; termios.tcflush(sys.stdin, termios.TCIFLUSH)' 2>/dev/null || true
}

# Ask <prompt> and set the variable <name> to the answer, or to <default> on Enter.
# With AUTO, take <default> without asking, and print the question so the log shows it.
ask() {
    local name=$1 default=$2 prompt=$3 reply
    if [ -n "$AUTO" ]; then
        echo "$prompt $default (auto)"
        reply=$default
    else
        read -r -p "$prompt" reply
        reply=${reply:-$default}
    fi
    printf -v "$name" '%s' "$reply"
}

stop_unattended() {
    echo "$(red "[Error] Stopping the unattended deploy: this needs someone to fix it (see above).")"
    clean_exit
}

# Wait for Enter after <prompt>, for someone to fix what failed. With AUTO no one will,
# so end the deploy instead.
pause() {
    if [ -n "$AUTO" ]; then
        stop_unattended
    fi
    read -r -p "$1"
}

# Show a looping y/n prompt. With AUTO the answer is no: these ask whether to go ahead
# despite a problem.
wait_yn() {
    local prompt=$1

    if [ -n "$AUTO" ]; then
        echo "$prompt n (auto)"
        stop_unattended
    fi
    while true; do
        read -p "$prompt (y/n) " yn
        case $yn in
            [Yy]* ) break;;
            [Nn]* ) clean_exit;;
            * ) ;;
        esac
    done
}

# Look for uncommitted changes in <repo dir> on every server, which the deploy would
# overwrite, and ask whether to go on if there are any.
check_for_local_changes() {
    local repo_dir=$1 name
    echo "Checking for changes in $repo_dir on the servers..."
    for name in ${SERVERS:-$ALL_HOSTNAMES}; do
        # Not there yet, or not a git repo yet (e.g. a failure before git init): nothing to lose.
        queue_server_job "$name" changes "
            [ -d $repo_dir/.git ] || exit 0
            cd $repo_dir
            changes=\$(sudo git status --porcelain --untracked-files=all)
            [ -z \"\$changes\" ] && exit 0
            echo \"\$changes\"
            echo
            sudo git diff
            exit 1
        "
    done
    run_server_jobs && return 0
    wait_yn "The deploy will overwrite the changes above. Continue anyway?"
}

# Access, critical crons and storage, on every server at once in one table. A failure
# here is better fixed before the deploy is announced or anything is copied.
preflight_checks() {
    echo ""
    echo "Pre-flight checks..."
    local name
    for name in ${SERVERS:-$ALL_HOSTNAMES}; do
        queue_server_job "$name" access "sudo usermod -a -G docker \"\$USER\""
    done
    start_storage_checks
    if [ -z "$KILL_CRON" ]; then
        # [o]ldump etc., so the pattern can't match this command's own command line.
        queue_server_job ol-home0 crons "! ps -ef | grep -E '[o]ldump.sh|[p]rocess_partner_data.sh|[p]romise_batch_imports.py'"
        # The hourly cover archival in the covers-cron container; recreating it mid-run leaves a truncated zip.
        queue_server_job ol-covers1 crons "! ps -ef | grep -E '[c]overstore/archive.py'"
    fi
    run_server_jobs && return 0
    case "$FAILED_CHECKS" in *" access "*)
        echo "access: these checks can't answer prompts. If ssh wanted a password or to confirm a host key, ssh to that server once by hand." ;;
    esac
    case "$FAILED_CHECKS" in *" crons "*)
        echo "crons: critical jobs are running (listed above). Wait for them to finish, or set KILL_CRON=1 and run again to deploy anyway." ;;
    esac
    case "$FAILED_CHECKS" in *" storage "*)
        print_storage_advice ;;
    esac
    return 1
}

# Extract <tarball> on every server as <destination>, replacing what's there. The
# tarball's top directory must be named like <destination>'s last part.
copy_to_servers() {
    local tarball=$1 destination=$2 name
    echo "Copying to the servers..."
    for name in ${SERVERS:-$ALL_HOSTNAMES}; do
        queue_server_job "$name" copy "
            set -e
            sudo rm -rf $destination
            sudo tar -xzf - -C $(dirname "$destination")
        " "$tarball"
    done
    run_server_jobs
}

ssh_docker_compose() {
    local COMPOSE_FILE="compose.yaml:compose.production.yaml"
    local REPO_DIR="/opt/openlibrary"
    local SERVER="$1"
    shift
    local COMPOSE_COMMAND="$*"

    echo -n "$(bold "[Now] Running \`docker compose $COMPOSE_COMMAND\` on $SERVER:")"
    ssh "$SERVER" "
        set -e
        cd $REPO_DIR
        COMPOSE_FILE='$COMPOSE_FILE' HOSTNAME=\$HOSTNAME docker compose --profile '$(echo $SERVER | cut -f1 -d .)' $COMPOSE_COMMAND
    "
    echo ""
}

reset_hard() {
    HOSTNAMES=${SERVERS:-$WEB_HOSTNAMES}
    FQDNS=$(echo $HOSTNAMES | sed "s/ /$SERVER_SUFFIX /g")$SERVER_SUFFIX

    echo "$(bold "[Now] Performing clean docker reset of $HOSTNAMES containers")"
    for SERVER in $FQDNS; do
        echo "Resetting $SERVER container (docker down up)..."
        ssh_docker_compose $SERVER down
        ssh_docker_compose $SERVER up --no-deps -d
    done
}

deploy_olsystem() {
    HOSTNAMES=${SERVERS:-$ALL_HOSTNAMES}
    FQDNS=$(echo $HOSTNAMES | sed "s/ /$SERVER_SUFFIX /g")$SERVER_SUFFIX

    echo "$(bold "[Now] Starting $REPO deployment at $(date)")"
    echo "Deploying to: $HOSTNAMES"

    if [ -z "$PREFLIGHT_PASSED" ]; then
        until preflight_checks; do
            pause "Press Enter to retry..."
        done
    fi

    cd $DEPLOY_DIR

    CLEANUP=${CLEANUP:-1}
    CLONE_URL=${CLONE_URL:-"git@github.com:internetarchive/olsystem.git"}
    REPO=${REPO:-"olsystem"}
    REPO_NEW="${REPO}_new"
    REPO_PREVIOUS="${REPO}_previous"

    echo ""
    check_for_local_changes "/opt/$REPO"
    echo ""

    cd $DEPLOY_DIR
    if [ -d "$DEPLOY_DIR/$REPO_NEW" ]; then
        cleanup "$DEPLOY_DIR/$REPO_NEW"
    fi

    # Get the latest code
    echo -ne "Cloning $REPO repo ... "
    git clone --depth=1 "$CLONE_URL" $REPO_NEW 2> /dev/null
    echo -n "✔ (SHA: $(git -C $REPO_NEW rev-parse HEAD | cut -c -7))"
    # compress the repo to speed up the transfer. COPYFILE_DISABLE stops macOS tar
    # from adding ._* AppleDouble entries, which extract as junk files on the servers.
    COPYFILE_DISABLE=1 tar -czf $REPO_NEW.tar.gz $REPO_NEW
    echo " ($(du -h $REPO_NEW.tar.gz | cut -f1) compressed)"

    if ! copy_to_servers "$DEPLOY_DIR/$REPO_NEW.tar.gz" "/opt/$REPO_NEW"; then
        cleanup "${DEPLOY_DIR}/olsystem"
        exit 1
    fi

    echo ""
    echo "Final swap..."
    for SERVER in $FQDNS; do
        echo -n "   $SERVER ... "

        if OUTPUT=$(ssh $SERVER "
            set -e
            sudo chown -R root:staff /opt/$REPO_NEW
            sudo chmod -R g+rwX /opt/$REPO_NEW

            sudo rm -rf /opt/$REPO_PREVIOUS || true
            if [ -d /opt/$REPO ]; then
                sudo mv /opt/$REPO /opt/$REPO_PREVIOUS
            fi
            sudo mv /opt/$REPO_NEW /opt/$REPO
        "); then
            echo "$(green ✓)"
        else
            echo "$(yellow ⚠)"
            echo "$OUTPUT"
            cleanup "${DEPLOY_DIR}/olsystem"
            exit 1
        fi
    done

    # Gate here, inside the function, NOT at the wizard's call site. A rule fix is
    # an olsystem-only change, so it ships via `deploy.sh olsystem` rather than by
    # running the whole weekly wizard -- and that CLI path would skip a gate that
    # lived in deploy_wizard. The highest-risk deploy would have been the
    # unguarded one. Keeping the call here means there is exactly one call site
    # per deploy function and no way to reach the swap without it.
    if [[ "$REPO" == "olsystem" ]]; then
        check_nginx_config olsystem
    fi

    if [[ "$NGINX_CHECK_SKIPPED" == "1" ]]; then
        echo ""
        echo "$(yellow "[Warning] This deploy ran with SKIP_NGINX_CHECK=1. The nginx config")"
        echo "$(yellow "          was NOT validated. A bad ruleset will surface as an [emerg]")"
        echo "$(yellow "          the next time nginx restarts (olsystem#420).")"
    fi

    echo "Finished $REPO deployment at $(date)"
    echo "[Info] To reboot the servers, please run scripts/deployments/restart_all_servers.sh"
    if [ $CLEANUP -eq 1 ]; then
        cleanup "${DEPLOY_DIR}/olsystem"
    fi

    # Present follow-up options
    echo "[Next] Run openlibrary deploy (~12m00 as of 2024-12-09):"
    echo "time ${DEPLOY_SHA:+DEPLOY_SHA=$DEPLOY_SHA }SERVER_SUFFIX='$SERVER_SUFFIX' ./scripts/deployment/deploy.sh openlibrary"
}

tag_deploy() {
    local REPO_DIR="${DEPLOY_DIR}/openlibrary"
    if [ ! -d "$REPO_DIR/.git" ]; then
        REPO_DIR="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel)"
        local HEAD_SHA
        HEAD_SHA="$(git -C "$REPO_DIR" rev-parse --short HEAD)"
        echo "$(yellow "[Warning] Deploy clone not found; fallback to local repo at $REPO_DIR")"
        echo "          Local HEAD is $HEAD_SHA — confirm this matches what was deployed."
        ask confirm N "Tag production as $HEAD_SHA from the local repo? [y/N]..."
        if [[ ! "$confirm" =~ ^[Yy]$ ]]; then
            echo "[Abort] Cancelled. Verify the correct commit is checked out before re-running."
            return 1
        fi
    fi
    if ! git -C "$REPO_DIR" rev-parse "$DEPLOY_TAG" >/dev/null 2>&1; then
        echo "[Info] Tagging deploy as $DEPLOY_TAG"
        git -C "$REPO_DIR" tag "$DEPLOY_TAG"
        git -C "$REPO_DIR" push git@github.com:internetarchive/openlibrary.git "$DEPLOY_TAG"
    else
        echo "[Info] Tag '$DEPLOY_TAG' already exists. Skipping creation."
    fi

    # Always update and push the 'production' tag
    git -C "$REPO_DIR" tag -f production
    git -C "$REPO_DIR" push -f git@github.com:internetarchive/openlibrary.git production
}

tag_release() {
    local REPO_DIR="${DEPLOY_DIR}/openlibrary"
    if [ ! -d "$REPO_DIR/.git" ]; then
        REPO_DIR="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel)"
        echo "$(yellow "[Warning] Deploy clone not found; reading tags from local repo at $REPO_DIR")"
    fi
    LATEST_TAG_NAME=$(git -C "$REPO_DIR" describe --tags --abbrev=0)
    echo "$(bold "[Now] Generate release: https://github.com/internetarchive/openlibrary/releases/new?tag=$LATEST_TAG_NAME")"
}

# Sets DEPLOY_SHA to the head of GIT_BRANCH (default master), unless it's already set,
# e.g. DEPLOY_SHA=<full sha> in the environment to deploy an older commit.
resolve_deploy_sha() {
    if [ -z "$DEPLOY_SHA" ]; then
        local git_branch="${GIT_BRANCH:-master}"
        DEPLOY_SHA=$(git ls-remote https://github.com/internetarchive/openlibrary.git "refs/heads/$git_branch" | cut -f1)
        if [ -z "$DEPLOY_SHA" ]; then
            echo "$(red "[Error] Couldn't find the head of the $git_branch branch on GitHub.")"
            return 1
        fi
        echo "[Info] Deploying $git_branch's head, ${DEPLOY_SHA:0:12}. Later merges won't be in this deploy."
    fi
    if [[ ! "$DEPLOY_SHA" =~ ^[0-9a-f]{40}$ ]]; then
        echo "$(red "[Error] DEPLOY_SHA must be a full 40-character lowercase commit SHA, not '$DEPLOY_SHA'.")"
        return 1
    fi
}

check_olbase_image_built() {
    resolve_deploy_sha || return 1
    echo "$(bold "[Now] Checking that olbase has built ${DEPLOY_SHA:0:12}")"
    if fetch_olbase_digest; then
        echo "$(green ✓) openlibrary/olbase:${DEPLOY_SHA:0:12} is built."
        return 0
    fi
    echo "$(red "✗ openlibrary/olbase:${DEPLOY_SHA:0:12} isn't on Docker Hub (not built yet, or Docker Hub couldn't be reached).")"
    echo -e "$(bold "[Now] Manage docker image build status at: https://github.com/internetarchive/openlibrary/actions/workflows/olbase.yaml")"
    return 1
}

# Start the olbase build of DEPLOY_SHA with the gh CLI, if installed, so it builds during
# the rest of the deploy, or use the one already running, e.g. from a deploy that was
# stopped: olbase's concurrency group would queue a second one behind it.
# Sets OLBASE_RUN_ID. Returns 1 if gh is missing or the dispatch fails.
start_olbase_build() {
    resolve_deploy_sha || return 1
    command -v gh &> /dev/null || return 1
    local run_url
    # Matches on olbase.yaml's run-name, the only place a run shows the commit it builds.
    run_url=$(gh run list --repo internetarchive/openlibrary --workflow olbase.yaml \
        --json displayTitle,status,url \
        --jq ".[] | select(.status != \"completed\" and .displayTitle == \"olbase $DEPLOY_SHA\") | .url" 2>/dev/null | head -n 1)
    if [ -n "$run_url" ]; then
        OLBASE_RUN_ID=${run_url##*/}
        echo "$(green ✓) An olbase build of ${DEPLOY_SHA:0:12} is already running: $run_url"
        return 0
    fi
    run_url=$(gh workflow run olbase.yaml --repo internetarchive/openlibrary --ref "${GIT_BRANCH:-master}" -f sha="$DEPLOY_SHA" | grep /actions/runs/) || return 1
    OLBASE_RUN_ID=${run_url##*/}
    echo "$(green ✓) Started olbase build of ${DEPLOY_SHA:0:12}: $run_url"
}

# Start the olbase build of DEPLOY_SHA, or without gh, ask the deployer to.
request_olbase_build() {
    start_olbase_build && return
    echo "Start it at https://github.com/internetarchive/openlibrary/actions/workflows/olbase.yaml with 'Run workflow',"
    echo "branch ${GIT_BRANCH:-master}, and this in the commit SHA field: $DEPLOY_SHA"
    pause "Once you've clicked 'Run workflow', press Enter to continue..."
}

# Wait until olbase has built DEPLOY_SHA, watching the build start_olbase_build found or started.
wait_for_olbase_image() {
    local watch_failed="" rechecks=0
    if [ -n "$OLBASE_RUN_ID" ]; then
        # Ctrl-C here stops only the watch: while it runs, deploy.sh's own Ctrl-C handler
        # (which ends the deploy) is swapped for one that just says so. gh still gets the
        # signal, since a handler, unlike an ignored signal, isn't inherited.
        trap 'echo ""; echo "Stopped watching; checking the image instead."' SIGINT
        gh run watch "$OLBASE_RUN_ID" --repo internetarchive/openlibrary --exit-status --compact --interval 30 || watch_failed=1
        trap 'handle_exit' SIGINT
    fi
    until check_olbase_image_built; do
        if [ -z "$AUTO" ]; then
            read -r -p "Image not built yet. Check the olbase build, then press Enter to recheck..."
        elif [ -z "$watch_failed" ] && [ $((rechecks += 1)) -le 10 ]; then
            # Docker Hub can lag the end of the build a little. After a failed build
            # (or a failed watch), waiting won't bring the image.
            sleep 30
        else
            stop_unattended
        fi
    done
    # Keys pressed during the watch (e.g. Enter to check it's alive) would otherwise
    # answer the next prompt.
    discard_typeahead
}

deploy_openlibrary() {
    HOSTNAMES=${SERVERS:-$ALL_HOSTNAMES}
    FQDNS=$(echo $HOSTNAMES | sed "s/ /$SERVER_SUFFIX /g")$SERVER_SUFFIX

    echo "$(bold "[Now] Deploying openlibrary")"
    resolve_deploy_sha || exit 1

    cd $DEPLOY_DIR
    if [ -d "$DEPLOY_DIR/openlibrary" ]; then
        cleanup "$DEPLOY_DIR/openlibrary"
    fi
    if [ -d "$DEPLOY_DIR/openlibrary_new" ]; then
        cleanup "$DEPLOY_DIR/openlibrary_new"
    fi
    echo -ne "Fetching openlibrary at ${DEPLOY_SHA:0:12} ... "
    git init -q openlibrary
    if ! git -C openlibrary fetch -q --depth=1 "https://github.com/internetarchive/openlibrary.git" "$DEPLOY_SHA"; then
        echo "$(red "[Error] Couldn't fetch $DEPLOY_SHA from GitHub; is it a pushed commit?")"
        cleanup "${DEPLOY_DIR}/openlibrary"
        exit 1
    fi
    git -C openlibrary checkout -q FETCH_HEAD
    echo "✔"
    echo ""

    if ! check_olbase_image_built; then
        cleanup "${DEPLOY_DIR}/openlibrary"
        exit 1
    fi

    until preflight_checks; do
        pause "Press Enter to retry..."
    done

    check_for_local_changes /opt/openlibrary
    echo ""

    mkdir -p openlibrary_new
    cp -r openlibrary/compose*.yaml openlibrary_new
    # Don't copy over compose.override.yaml ; local dev only. If that file is accidentally
    # used on our prod servers, it could result in data loss.
    rm -f openlibrary_new/compose.override.yaml
    cp -r openlibrary/docker openlibrary_new
    cp -r openlibrary/scripts openlibrary_new
    cp -r openlibrary/conf openlibrary_new
    # scripts/obfi.sh reads the shared bot list from ../openlibrary/utils/
    mkdir -p openlibrary_new/openlibrary/utils
    cp openlibrary/openlibrary/utils/bot_user_agents.txt openlibrary_new/openlibrary/utils/
    COPYFILE_DISABLE=1 tar -czf openlibrary_new.tar.gz openlibrary_new

    if [[ "$SKIP_OL_TRANSFER_CODE" != "1" ]]; then
        if ! copy_to_servers "$DEPLOY_DIR/openlibrary_new.tar.gz" /opt/openlibrary_new; then
            cleanup "${DEPLOY_DIR}/openlibrary"
            exit 1
        fi

        echo ""
        echo "Final swap..."
        for SERVER in $FQDNS; do
            echo -n "   $SERVER ... "

            # Fix file ownership, back up the current copy to openlibrary_previous, swap in the
            # new one, then make it into a git repo so local mods are easy to track.
            if OUTPUT=$(ssh $SERVER "
                set -e
                sudo chown -R root:staff /opt/openlibrary_new
                sudo chmod -R g+rwX /opt/openlibrary_new

                sudo rm -rf /opt/openlibrary_previous || true
                if [ -d /opt/openlibrary ]; then
                    sudo mv /opt/openlibrary /opt/openlibrary_previous
                fi
                sudo mv /opt/openlibrary_new /opt/openlibrary

                cd /opt/openlibrary
                sudo git init 2>&1 > /dev/null
                sudo git add . > /dev/null
                sudo git commit -m 'Deployed openlibrary' > /dev/null
            "); then
                echo "$(green ✓)"
            else
                echo "$(yellow ⚠)"
                echo "$OUTPUT"
                cleanup "${DEPLOY_DIR}/openlibrary"
                exit 1
            fi
        done

        if ! prune_docker image; then
            cleanup "${DEPLOY_DIR}/openlibrary"
            exit 1
        fi
    fi

    if [[ "$SKIP_OL_TRANSFER_IMAGES" != "1" ]]; then
        echo ""
        echo "Pull the latest docker images..."
        local pull_attempts=1
        until deploy_images; do
            # Retrying can fix a dropped download, but not every time.
            if [ -n "$AUTO" ] && [ $((pull_attempts++)) -ge 3 ]; then
                choice=n
            else
                ask choice Y "Pulling images failed, retry? [Y/n] "
            fi
            if [[ ! "$choice" =~ ^[Yy]$ ]]; then
                echo "Aborting deployment."
                clean_exit
            fi
        done
    fi

    # Gate again, and this is not redundant with the one in deploy_olsystem.
    # docker/nginx.conf and docker/web_nginx.conf are bind-mounted out of
    # /opt/openlibrary, which is still PRE-deploy when the olsystem gate runs, so
    # that gate validates new-olsystem against old-nginx.conf -- a combination
    # that never actually serves. Coupled changes slip straight through it: an
    # openlibrary PR adding `include /olsystem/etc/nginx/thing.conf` alongside an
    # olsystem PR adding the file passes there (old conf, no include) and then
    # [emerg]s at restart. Only here do both halves exist together.
    #
    # Runs before tag_deploy so a broken deploy is not tagged as good, and before
    # recreate_services so the live containers are still serving the old config.
    check_nginx_config openlibrary

    if [[ "$TAG_DEPLOY" == "1" ]]; then
        tag_deploy
    fi

    if [[ "$NGINX_CHECK_SKIPPED" == "1" ]]; then
        echo ""
        echo "$(yellow "[Warning] This deploy ran with SKIP_NGINX_CHECK=1. The nginx config")"
        echo "$(yellow "          was NOT validated. A bad ruleset will surface as an [emerg]")"
        echo "$(yellow "          the next time nginx restarts (olsystem#420).")"
    fi

    echo "Finished production deployment at $(date)"
    echo "To reboot the servers, please run scripts/deployments/restart_all_servers.sh"

    echo "[Info] Skipping booklending utils; see \`deploy.sh utils\`"
    echo "[Next] Run review aka are_servers_in_sync.sh (~50s as of 2024-12-09):"
    echo "time ./scripts/deployment/deploy.sh review"
}

SPINNER_FRAMES=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏)

# Sets ELAPSED to <seconds> as text, e.g. 75 -> "1m15s". A variable rather than output,
# since spinners call it every tick and $(...) would start a subshell each time.
format_elapsed() {
    if [ "$1" -lt 60 ]; then
        ELAPSED="${1}s"
    else
        printf -v ELAPSED '%dm%02ds' $(($1 / 60)) $(($1 % 60))
    fi
}

# Wait for background job <pid>, then print ✓ or ✗ and how long it took; returns the
# job's exit status. On a terminal, shows a spinner and the elapsed time meanwhile,
# after whatever is already on the line.
wait_with_spinner() {
    local pid=$1 start=$SECONDS n=0 rc=0
    if [ -t 1 ]; then
        printf '%s' $'\e7'  # save the cursor position
        while kill -0 "$pid" 2>/dev/null; do
            format_elapsed $((SECONDS - start))
            printf '%s\033[K%s %s' $'\e8' "${SPINNER_FRAMES[n % ${#SPINNER_FRAMES[@]}]}" "$ELAPSED"
            n=$((n + 1))
            sleep 0.1
        done
        printf '%s\033[K' $'\e8'
    fi
    wait "$pid" || rc=$?
    format_elapsed $((SECONDS - start))
    if [ $rc -eq 0 ]; then
        echo "$(green ✓) ($ELAPSED)"
    else
        echo "$(red ✗) ($ELAPSED)"
    fi
    return $rc
}

SERVER_JOB_NAMES=()
SERVER_JOB_CHECKS=()
SERVER_JOB_COMMANDS=()
SERVER_JOB_INPUTS=()
SERVER_JOB_RESULTS=()

# Queue <remote command> to run over ssh on <server> (a hostname without $SERVER_SUFFIX),
# as <check>, the column run_server_jobs shows it in. The command reads [input file] on
# its stdin, if given.
queue_server_job() {
    SERVER_JOB_NAMES+=("$1")
    SERVER_JOB_CHECKS+=("$2")
    SERVER_JOB_COMMANDS+=("$3")
    SERVER_JOB_INPUTS+=("${4:-/dev/null}")
}

# Prints the index of <value> among the remaining arguments, or nothing.
index_of() {
    local value=$1 i=0 item
    shift
    for item in "$@"; do
        if [ "$item" = "$value" ]; then
            echo "$i"
            return
        fi
        i=$((i + 1))
    done
}

# At most this many at once: the servers are reached through IA's ssh gateway, which
# drops new connections when too many start at the same moment.
MAX_SSH_CONNECTIONS=6

# Run the queued server jobs in the background, then print "<check> failed on <server>:"
# and the output of each one that failed, once per server that ssh couldn't reach. Sets
# SERVER_JOB_RESULTS to the jobs' exit statuses, and FAILED_CHECKS to the failed checks,
# space-separated with a space at each end; returns 1 if any failed. On a terminal, shows a table with a row per server and a column per
# check, redrawn in place: a spinner and the elapsed time while a check runs, then ✓ or ✗
# and how long it took.
run_server_jobs() {
    local i r c n=0 next=0 active running frame line ok_mark fail_mark text visible padding output failed=0 width=10
    local rows=() cols=() job_row=() job_col=() pids=() outputs=() started=() times=() cells=()
    SERVER_JOB_RESULTS=()
    for i in "${!SERVER_JOB_NAMES[@]}"; do
        r=$(index_of "${SERVER_JOB_NAMES[$i]}" "${rows[@]}")
        if [ -z "$r" ]; then
            r=${#rows[@]}
            rows+=("${SERVER_JOB_NAMES[$i]}")
        fi
        c=$(index_of "${SERVER_JOB_CHECKS[$i]}" "${cols[@]}")
        if [ -z "$c" ]; then
            c=${#cols[@]}
            cols+=("${SERVER_JOB_CHECKS[$i]}")
        fi
        job_row[$i]=$r
        job_col[$i]=$c
    done
    if [ -t 1 ]; then
        ok_mark=$(green ✓)
        fail_mark=$(red ✗)
        printf '   %-12s' ''
        for c in "${!cols[@]}"; do printf '%-*s' "$width" "${cols[$c]}"; done
        echo
        for r in "${!rows[@]}"; do echo; done
    fi
    while true; do
        active=0
        for i in "${!pids[@]}"; do
            if [ -z "${SERVER_JOB_RESULTS[$i]}" ]; then
                active=$((active + 1))
            fi
        done
        while [ "$next" -lt "${#SERVER_JOB_NAMES[@]}" ] && [ "$active" -lt "$MAX_SSH_CONNECTIONS" ]; do
            output=$(mktemp "$JOB_OUTPUT_DIR/XXXXXX")
            # BatchMode: a background ssh fails on a password or host key prompt instead
            # of drawing it over the wizard. -S none: its own connection, since one reused
            # from before the access check would lack the docker group that check adds.
            ssh -o BatchMode=yes -o ConnectTimeout=10 -S none "${SERVER_JOB_NAMES[$next]}${SERVER_SUFFIX}" "${SERVER_JOB_COMMANDS[$next]}" \
                < "${SERVER_JOB_INPUTS[$next]}" &> "$output" &
            pids[$next]=$!
            outputs[$next]=$output
            started[$next]=$SECONDS
            next=$((next + 1))
            active=$((active + 1))
        done
        running=0
        cells=()
        for i in "${!SERVER_JOB_NAMES[@]}"; do
            if [ -z "${pids[$i]}" ]; then
                running=$((running + 1))
                continue
            fi
            if [ -z "${SERVER_JOB_RESULTS[$i]}" ] && ! kill -0 "${pids[$i]}" 2>/dev/null; then
                SERVER_JOB_RESULTS[$i]=0
                wait "${pids[$i]}" || SERVER_JOB_RESULTS[$i]=$?
                format_elapsed $((SECONDS - started[i]))
                times[$i]=$ELAPSED
            fi
            if [ -z "${SERVER_JOB_RESULTS[$i]}" ]; then
                running=$((running + 1))
                format_elapsed $((SECONDS - started[i]))
                text="${SPINNER_FRAMES[n % ${#SPINNER_FRAMES[@]}]} $ELAPSED"
                visible=$((2 + ${#ELAPSED}))
            elif [ "${SERVER_JOB_RESULTS[$i]}" -eq 0 ]; then
                text="$ok_mark ${times[$i]}"
                visible=$((2 + ${#times[$i]}))
            else
                text="$fail_mark ${times[$i]}"
                visible=$((2 + ${#times[$i]}))
            fi
            printf -v padding '%*s' $((width - visible)) ''
            cells[${job_row[$i]} * ${#cols[@]} + ${job_col[$i]}]="$text$padding"
        done
        if [ -t 1 ]; then
            # Each frame is printed at once, so Ctrl-C can't land with the cursor mid-table.
            printf -v frame '\033[%dA' "${#rows[@]}"  # back up to the first server's line
            for r in "${!rows[@]}"; do
                printf -v line '\033[K   %-12s' "${rows[$r]}"
                for c in "${!cols[@]}"; do
                    text=${cells[r * ${#cols[@]} + c]}
                    if [ -z "$text" ]; then
                        printf -v text '%*s' "$width" ''
                    fi
                    line+=$text
                done
                frame+="$line"$'\n'
            done
            printf '%s' "$frame"
        fi
        n=$((n + 1))
        if [ "$running" -eq 0 ]; then
            break
        fi
        sleep 0.1
    done
    if [ ! -t 1 ]; then
        for i in "${!SERVER_JOB_NAMES[@]}"; do
            if [ "${SERVER_JOB_RESULTS[$i]}" -eq 0 ]; then
                echo "   ${SERVER_JOB_NAMES[$i]} ${SERVER_JOB_CHECKS[$i]} ... $(green ✓)"
            else
                echo "   ${SERVER_JOB_NAMES[$i]} ${SERVER_JOB_CHECKS[$i]} ... $(red ✗)"
            fi
        done
    fi
    FAILED_CHECKS=" "
    local unreachable=" "
    for i in "${!SERVER_JOB_NAMES[@]}"; do
        if [ "${SERVER_JOB_RESULTS[$i]}" -ne 0 ]; then
            # 255 is ssh failing to connect: say so once per server, not for each check.
            if [ "${SERVER_JOB_RESULTS[$i]}" -eq 255 ]; then
                case "$unreachable" in *" ${SERVER_JOB_NAMES[$i]} "*) continue ;; esac
                unreachable+="${SERVER_JOB_NAMES[$i]} "
            fi
            echo "$(red "${SERVER_JOB_CHECKS[$i]} failed on ${SERVER_JOB_NAMES[$i]}${SERVER_SUFFIX}:")"
            sed 's/^/      /' "${outputs[$i]}"
            FAILED_CHECKS+="${SERVER_JOB_CHECKS[$i]} "
            failed=1
        fi
    done
    rm -f "${outputs[@]}"
    SERVER_JOB_NAMES=() SERVER_JOB_CHECKS=() SERVER_JOB_COMMANDS=() SERVER_JOB_INPUTS=()
    return $failed
}

# Sets OLBASE_DIGEST to the digest of the amd64 image of openlibrary/olbase:<DEPLOY_SHA's
# first 12 characters>, or returns 1, silently, if Docker Hub doesn't have it.
# Servers pull by digest because their registry mirror caches tags and could serve a stale
# one if the commit is rebuilt. The amd64 image's digest, not the multi-arch list's: the
# tag only becomes that list when combine-manifests runs, minutes after the amd64 image
# is pushed.
fetch_olbase_digest() {
    resolve_deploy_sha || return 1
    local digest
    digest=$(curl -s "https://hub.docker.com/v2/repositories/openlibrary/olbase/tags/${DEPLOY_SHA:0:12}" |
        jq -r '.images[]? | select(.architecture == "amd64") | .digest' 2>/dev/null) || true
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
    OLBASE_DIGEST=$digest
}

NEXUS_WARM_PID=""

# Start pulling olbase@<digest> on one server in the background, before all the servers
# pull it at once. Their registry mirror (nexus) goes to Docker Hub on a cache miss once
# per server asking, so parallel cold pulls each count against Docker Hub's rate limit;
# after this pull they're cache hits. Does nothing if <digest> is already being pulled,
# and replaces a pull of a different digest.
start_nexus_warm() {
    local digest=$1
    if [ -n "$NEXUS_WARM_PID" ]; then
        if [ "$NEXUS_WARM_DIGEST" = "$digest" ]; then
            return 0
        fi
        kill "$NEXUS_WARM_PID" 2>/dev/null || true
        wait "$NEXUS_WARM_PID" 2>/dev/null || true
        rm -f "$NEXUS_WARM_OUTPUT"
        echo "   Replacing the nexus warm of olbase@${NEXUS_WARM_DIGEST}."
    fi
    NEXUS_WARM_DIGEST=$digest
    NEXUS_WARM_SERVER=$(echo "${SERVERS:-$ALL_HOSTNAMES}" | awk '{print $1}')
    NEXUS_WARM_OUTPUT=$(mktemp "$JOB_OUTPUT_DIR/XXXXXX")
    # BatchMode and -S none: see run_server_jobs.
    ssh -o BatchMode=yes -S none "${NEXUS_WARM_SERVER}${SERVER_SUFFIX}" "docker pull openlibrary/olbase@${digest}" &> "$NEXUS_WARM_OUTPUT" &
    NEXUS_WARM_PID=$!
    echo "   Warming the nexus cache on ${NEXUS_WARM_SERVER} in the background (olbase@${digest})"
}

# For the wizard: start the warm as soon as the image exists, so it runs during the steps
# before the image pull. deploy_openlibrary looks the digest up again, and deploy_images
# re-warms if it changed (the commit was rebuilt).
start_nexus_warm_early() {
    if ! fetch_olbase_digest || ! start_nexus_warm "$OLBASE_DIGEST"; then
        echo "$(yellow "[Warning] Couldn't start warming the nexus cache early; it'll run just before the image pull.")"
    fi
}

wait_nexus_warm() {
    local rc=0
    echo -n "   Waiting for the nexus warm on ${NEXUS_WARM_SERVER} ... "
    wait_with_spinner "$NEXUS_WARM_PID" || rc=$?
    if [ $rc -ne 0 ]; then
        echo "Failed to warm the nexus cache on ${NEXUS_WARM_SERVER}"
        echo "Output:"
        cat "$NEXUS_WARM_OUTPUT"
    fi
    rm -f "$NEXUS_WARM_OUTPUT"
    NEXUS_WARM_PID=""
    return $rc
}

deploy_images() {
    HOSTNAMES=${SERVERS:-$ALL_HOSTNAMES}

    local COMPOSE_FILE="/opt/openlibrary/compose.yaml:/opt/openlibrary/compose.production.yaml"

    # Set by deploy_openlibrary's image check when it runs first, so this pulls the image
    # that check passed.
    if [ -z "$OLBASE_DIGEST" ] && ! fetch_olbase_digest; then
        echo "$(red "[Error] Couldn't get the digest of openlibrary/olbase:${DEPLOY_SHA:0:12} from Docker Hub; has olbase built it?")"
        return 1
    fi
    start_nexus_warm "$OLBASE_DIGEST"
    wait_nexus_warm || return 1

    for SERVER_NAME in $HOSTNAMES; do
        queue_server_job "$SERVER_NAME" pull "
            set -e;
            docker pull openlibrary/olbase@${OLBASE_DIGEST}
            echo 'FROM openlibrary/olbase@${OLBASE_DIGEST}' | docker build --tag openlibrary/olbase:latest -f - .
            COMPOSE_FILE='${COMPOSE_FILE}' HOSTNAME=\$HOSTNAME docker compose --profile ${SERVER_NAME} pull
            source /opt/olsystem/bin/build_env.sh;
            COMPOSE_FILE='${COMPOSE_FILE}' HOSTNAME=\$HOSTNAME docker compose --profile ${SERVER_NAME} build
        "
    done
    echo "Waiting for all servers to finish pulling images..."
    run_server_jobs
}

check_servers_in_sync() {
    echo "$(bold "[Now] Ensuring git repo & docker images in sync across servers (~50s as of 2024-12-09):")"
    time SERVER_SUFFIX="$SERVER_SUFFIX" "$SCRIPT_DIR/are_servers_in_sync.sh"
    echo "[Next] Run restart on all servers (~3m as of 2024-12-09):"
    echo "time SERVER_SUFFIX='$SERVER_SUFFIX' ./scripts/deployment/deploy.sh rebuild"
}

# Fails a server with less than 2GB free on any of the mounts at /, /1 or /2.
start_storage_checks() {
    local name
    for name in ${SERVERS:-$ALL_HOSTNAMES}; do
        queue_server_job "$name" storage "
            sudo df -B1 | grep -E ' /[12]?\$' | awk '\$4 < 2147483648 { low = 1 } END { exit low }' && exit 0
            echo 'Less than 2GB free:'
            sudo df -h | grep -E ' /[12]?\$'
            exit 1
        "
    done
}

print_storage_advice() {
    echo "storage: some servers have less than 2GB of free space. Please free up space before proceeding."
    echo "Run the docker builder cache prune command on the failing servers to free up space."
    echo "eg. ssh FOO docker builder prune -f"
    echo ""
    echo "This command takes a while to run; 10 - 50 minutes. Note you CANNOT run any other docker "
    echo "commands while this is running. Also note that you CANNOT kill the prune command once it has "
    echo "started. If you do it will continue to run in the background, and docker commands will still "
    echo "not work until it finishes."
}

check_server_storage() {
    echo "Checking server storage space..."
    start_storage_checks
    run_server_jobs && return 0
    print_storage_advice
    return 1
}

prune_docker () {
    HOSTNAMES=${SERVERS:-$ALL_HOSTNAMES}
    FQDNS=$(echo $HOSTNAMES | sed "s/ /$SERVER_SUFFIX /g")$SERVER_SUFFIX

    echo "$(bold "[Now] Prune docker images/cache...")"

    PRUNE_CMD=""
    for arg in "$@"; do
        if [[ "$arg" == "image" ]]; then
            PRUNE_CMD+="docker image prune -f;"
            # Images pulled by digest keep that name in the containerd image store, so prune never sees them as dangling.
            # Remove the untagged olbase ones; docker rmi refuses any image a container uses.
            PRUNE_CMD+='docker images openlibrary/olbase --format "{{.Tag}} {{.ID}}" | grep "^<none> " | cut -d" " -f2 | xargs -r docker rmi 2>/dev/null || true;'
        elif [[ "$arg" == "builder" ]]; then
            ask answer N "$(yellow "[Warning] Docker on servers MUST NOT be restarted while 'prune builder' running. Continue? [N/y]...")"
            if [[ "$answer" =~ ^[Yy]$ ]]; then
                PRUNE_CMD+="docker builder prune -f;"
            else
                echo "Abandoning prune"
                exit 1
            fi
        fi
    done

    for SERVER in $FQDNS; do
        echo -n "   $SERVER ... "

        if [[ -z "$PRUNE_CMD" ]]; then
            echo "$(red "[Error] Docker prune ran without image or builder args")"
            echo "deploy prune [image|builder]+"
            exit 1
        fi

        if OUTPUT=$(ssh $SERVER "$PRUNE_CMD" 2>&1); then
            echo "$(green ✓)"
        else
            echo "$(yellow ⚠)"
            echo "$OUTPUT"
            return 1
        fi
    done
    return 0
}

# Which compose service runs nginx on each host; the compose profile is the
# hostname. Hosts absent from this list don't run nginx.
#
# All three belong here, even though ol-www1/web_nginx is the only one that loads
# the ModSecurity ruleset (`modsecurity on` appears in docker/web_nginx.conf and
# nowhere else). Every nginx service mounts the shared docker/nginx.conf, which
# includes seven files out of /olsystem -- logging.conf, tagger.js, deny.conf,
# is_blessed_ip.conf, is_blessed_ua.conf, is_sus_ip.conf, ua_rate_limit_key.conf
# -- so a bad olsystem include crash-loops infobase_nginx and covers_nginx just
# as readily. Narrowing this map to ol-www1 would leave those unguarded.
nginx_service_for() {
    case "$1" in
        ol-www1)    echo "web_nginx" ;;
        ol-home0)   echo "infobase_nginx" ;;
        ol-covers1) echo "covers_nginx" ;;
        *)          echo "" ;;
    esac
}

# Validate the nginx config that the olsystem deploy just shipped.
#
# olsystem carries the ModSecurity ruleset and most of what nginx.conf includes,
# none of which goes through CI -- so a bad rule is not a failed deploy, it is an
# [emerg] the next time nginx starts, which takes the site down. See
# internetarchive/olsystem#420. docker/ol-nginx-start.sh now runs `nginx -t` before
# serving, so that failure is at least fast and legible rather than a crash loop,
# but the container is still down either way. Catching it at deploy time is what
# keeps it off the site: the running containers are still serving the previous
# (good) config and nothing is user-visible yet.
#
# Called twice, from deploy_olsystem and from deploy_openlibrary, and neither
# call alone is sufficient. The olsystem call runs while /opt/openlibrary is
# still pre-deploy, so it sees new rules against the OLD nginx.conf; the
# openlibrary call is the first point at which both halves of a coupled change
# exist together. Each catches what the other cannot.
#
# This MUST use `run --rm`, not `exec`. A bind mount is resolved to an inode when
# the container starts, and deploy_olsystem does not update /opt/olsystem in
# place -- it does `mv /opt/olsystem /opt/olsystem_previous` followed by
# `mv /opt/olsystem_new /opt/olsystem`. The running container keeps the old
# inode, which is now reachable at /opt/olsystem_previous, so `exec ... nginx -t`
# parses the PREVIOUS ruleset, passes, and the crash still arrives at restart.
# Being visible live is a property of editing a file inside a mounted directory,
# not of directory mounts as such: `mv` orphans a directory mount for exactly the
# same reason it orphans the single-FILE mounts that copy_to_servers orphans one
# function later. A fresh container re-resolves the path and sees the new rules.
#
# Never pass --service-ports here: it republishes the service's ports and fails
# with "port is already allocated" against the live container on :80/:443.
#
# This depends on the nginx services declaring `command:` and not `entrypoint:`
# (compose.production.yaml:132, 222, 260). `run ... nginx -t` overrides `command`,
# so the test runs directly. Were that key `entrypoint:`, the start script would
# run instead with `nginx -t` as ignored arguments, sail past its own check,
# reach `nginx -g "daemon off;"` and block forever -- a hung deploy holding a
# --rm container open. Converting command -> entrypoint looks like a harmless
# refactor and would silently break this gate.
#
# `run` also sidesteps an `exec` edge case -- `exec` against a container that
# happens to be down exits non-zero and would fail an otherwise healthy deploy.
#
# OLIMAGE is passed through for the same reason restart_servers.sh passes it: an
# operator who exports OLIMAGE=<tag> for a deploy gets it honoured at restart, so
# the gate has to resolve the same tag or it parses the config against one nginx
# build while a different one serves it. Unset is the normal case and still
# resolves ${OLIMAGE:-openlibrary/olbase:latest} -- the `:-` treats empty as
# unset -- which is what the live containers resolve too.
#
# THIS CHECK IS NOT READ-ONLY. It can mutate the tree it is validating, and that
# is worth knowing before you trust it. A fresh container resolves the
# single-FILE mounts (../olsystem/etc/cron.d/certbot,
# ../olsystem/etc/logrotate.d/nginx, and the per-service cron.d entries) against
# the NEWLY deployed /opt/olsystem. Where the new olsystem no longer ships one of
# those files, Docker creates an empty DIRECTORY at that host path, inside the
# tree just deployed. Verified, not theoretical. `exec` never did this, because
# it reused mounts resolved at the live container's start.
#
# Not a false-pass, and `recreate_services` does the same at restart, so the gate
# makes it earlier rather than new. Left unfixed deliberately: every guard we
# could see means parsing `docker compose config` over ssh to enumerate bind
# sources, which is fragile machinery defending against a state that is already a
# broken deploy -- if olsystem stopped shipping a file compose mounts, the live
# containers break at the next restart regardless. If you are debugging this,
# look for a zero-byte directory rather than a bad rule.
#
# It is also a standing argument for doing the test in ol-nginx-start.sh, where a
# container is coming up anyway, rather than in a separate `run`.
#
# Known false-abort, distinct from a false-pass: `nginx -t` opens the certs named
# in web_nginx.conf (ssl_certificate /etc/letsencrypt/...), which arrive via the
# letsencrypt-data volume. On a host where certbot has never run, the test fails
# on a missing cert and stops a deploy whose config is fine. If that happens,
# confirm it is the cert and not a rule before reaching for SKIP_NGINX_CHECK.
#
# $1 is which deploy is calling -- "olsystem" (default) or "openlibrary". It only
# steers the failure text, but it has to be passed: the two callers have just
# swapped different trees, so they need different repos named and different
# _previous paths offered for rollback. Telling an operator mid-deploy to roll
# back the wrong directory is its own outage.
check_nginx_config() {
    local CALLER="${1:-olsystem}"

    if [[ "$SKIP_NGINX_CHECK" == "1" ]]; then
        echo "$(yellow "[Warning] Skipping nginx config test (SKIP_NGINX_CHECK=1)")"
        # Re-announced at the end of the deploy. A warning printed only at the
        # moment it is set scrolls past during a 12-minute deploy, and the
        # failure mode for this gate is someone setting the skip once under
        # pressure and then keeping it set.
        NGINX_CHECK_SKIPPED=1
        return 0
    fi

    HOSTNAMES=${SERVERS:-$ALL_HOSTNAMES}
    local COMPOSE_FILE="compose.yaml:compose.production.yaml"
    local FAILED=0
    local CHECKED=0
    local SERVICE
    local CERT_FAILURE=0
    local RULE_FAILURE=0

    if [[ "$CALLER" == "openlibrary" ]]; then
        echo "$(bold "[Now] Re-testing nginx config, now against the newly deployed docker/ configs...")"
    else
        echo "$(bold "[Now] Testing nginx config against the newly deployed olsystem rules...")"
    fi
    for SERVER_NAME in $HOSTNAMES; do
        SERVICE=$(nginx_service_for "$SERVER_NAME")
        if [[ -z "$SERVICE" ]]; then
            continue
        fi
        CHECKED=1
        # Classify rather than making a human under time pressure do it. A missing cert
        # (exit 3) is a false-abort on a host certbot has never run on; a bad rule is the
        # thing this gate exists to catch. They need opposite responses and look alike in
        # a wall of nginx output.
        queue_server_job "$SERVER_NAME" nginx "
            cd /opt/openlibrary || exit 1
            output=\$(COMPOSE_FILE='$COMPOSE_FILE' HOSTNAME=\$HOSTNAME OLIMAGE='$OLIMAGE' docker compose --profile $SERVER_NAME run --rm --no-deps -T $SERVICE nginx -t 2>&1) && exit 0
            echo \"\$output\"
            echo \"\$output\" | grep -qE 'cannot load certificate|BIO_new_file' && exit 3
            exit 1
        "
    done

    if [ $CHECKED -eq 0 ]; then
        echo "   No nginx hosts in this deploy; nothing to test."
        return 0
    fi

    run_server_jobs || FAILED=1
    local rc
    for rc in "${SERVER_JOB_RESULTS[@]}"; do
        case $rc in
            0) ;;
            3) CERT_FAILURE=1 ;;
            *) RULE_FAILURE=1 ;;
        esac
    done

    if [ $FAILED -eq 1 ]; then
        echo ""
        if [ $RULE_FAILURE -eq 1 ]; then
            echo "$(red "[Error] nginx config test FAILED on one or more hosts (see output above).")"
            if [[ "$CALLER" == "openlibrary" ]]; then
                echo "        openlibrary is already deployed, but the new config is invalid --"
                echo "        restarting nginx now would take the site down (olsystem#420)."
                echo "        The running containers are still serving the previous config."
                echo ""
                echo "        The olsystem rules passed on their own earlier in this deploy,"
                echo "        so suspect docker/nginx.conf or docker/web_nginx.conf, which"
                echo "        ship from the openlibrary repo -- most likely an include or a"
                echo "        directive that expects an olsystem file that isn't there."
                echo ""
                echo "        Fix it in openlibrary and deploy again, or roll back using the"
                echo "        copy left in /opt/openlibrary_previous on each host."
            else
                echo "        olsystem is already deployed, but the new config is invalid --"
                echo "        restarting nginx now would take the site down (olsystem#420)."
                echo "        The running containers are still serving the previous config."
                echo ""
                echo "        Fix the ruleset in olsystem and deploy it again, or roll back"
                echo "        using the copy left in /opt/olsystem_previous on each host."
            fi
        fi
        if [ $CERT_FAILURE -eq 1 ]; then
            echo "$(red "[Error] nginx could not load a TLS certificate (see output above).")"
            if [ $RULE_FAILURE -eq 0 ]; then
                echo "        No rule syntax error was reported -- this looks like a"
                echo "        missing cert, not a bad ruleset. On a host where certbot"
                echo "        has never issued one, /etc/letsencrypt is empty and this"
                echo "        test aborts a deploy whose config is fine."
                echo "        Confirm the cert exists before treating this as a rule bug."
            fi
        fi
        echo ""
        echo "        To proceed anyway (NOT recommended), set SKIP_NGINX_CHECK=1."
        clean_exit
    fi

    return 0
}

recreate_services() {
    echo "$(bold "[Now] Restarting services, keep an eye on sentry/grafana (~3m as of 2024-12-09)")"
    echo "- Sentry: https://sentry.archive.org/organizations/ia-ux/issues/?project=7&statsPeriod=1d"
    echo "- Grafana: https://grafana.us.archive.org/d/000000176/open-library-dev?orgId=1&refresh=1m&from=now-6h&to=now"
    time SERVER_SUFFIX="$SERVER_SUFFIX" SERVERS="${SERVERS:-$ALL_HOSTNAMES}" "$SCRIPT_DIR/restart_servers.sh"
}

# Kubernetes (us-west-1-p01): see scripts/deployment/deploy_k8s.py.
# Usage: deploy_k8s [full commit SHA] [--push|--watch]; the SHA defaults to DEPLOY_SHA, then
# to the commit of the openlibrary step's clone. Before a push of a given SHA, it starts or
# waits on the olbase build of that commit if Docker Hub doesn't have its image.
deploy_k8s() {
    if ! command -v python3 &>/dev/null; then
        echo "$(red "[Error] The Kubernetes step needs python3; install it (e.g. https://www.python.org/downloads/) and run \`deploy.sh k8s ${DEPLOY_SHA:-<sha>}\`.")"
        return 1
    fi
    local sha="${1:-${DEPLOY_SHA:-}}"
    if [ -n "$sha" ] && [ "$2" != "--watch" ]; then
        DEPLOY_SHA=$sha
        resolve_deploy_sha || return 1
        if ! check_olbase_image_built; then
            request_olbase_build
            wait_for_olbase_image
        fi
    fi
    # `|| return` so a failure returns from here and deploy.sh's ERR trap cleans up.
    # -u keeps its output in order with git's when piped (e.g. into tee).
    python3 -u "$SCRIPT_DIR/deploy_k8s.py" "$DEPLOY_DIR" ${sha:+"$sha"} "${@:2}" || return
}

# `deploy.sh k8s [sha] [--push|--watch]`. With no SHA and no DEPLOY_SHA, a push offers
# master's head. --watch alone doesn't: it has to watch the commit an earlier push rolled out.
deploy_k8s_command() {
    if [ -z "$DEPLOY_SHA" ] && { [ -z "$1" ] || [ "$1" == "--push" ]; }; then
        resolve_deploy_sha || return 1
        echo "  $(github_api "repos/internetarchive/openlibrary/commits/$DEPLOY_SHA" | jq -r '.commit.message // empty | split("\n")[0]')"
        echo "  https://github.com/internetarchive/openlibrary/commit/$DEPLOY_SHA"
        ask confirm N "Deploy ${DEPLOY_SHA:0:12} to Kubernetes? [y/N]..."
        if [[ ! "$confirm" =~ ^[Yy]$ ]]; then
            echo "Not deploying."
            return 0
        fi
        deploy_k8s "$DEPLOY_SHA" "$@"
    elif [[ "$1" == --* ]]; then
        deploy_k8s "" "$@"  # deploy_k8s takes its first argument as the SHA
    else
        deploy_k8s "$@"
    fi
}

deploy_wizard() {
    # Pull openlibrary before continuing so we have latest deploy.sh. bash read this
    # function before the pull, so if the pull changed deploy.sh, start it again to run
    # the new one; DEPLOY_WIZARD_RESTARTED skips this step the second time.
    if [ -z "${DEPLOY_WIZARD_RESTARTED:-}" ]; then
        ask answer Y "$(bold "[Now] Switching to main branch and pulling latest changes? [Y/n]...")"
        if [[ "$answer" =~ ^[Yy]$ ]]; then
            local before
            before=$(cksum < "$SCRIPT_DIR/deploy.sh")
            git checkout master
            git pull https://github.com/internetarchive/openlibrary.git master
            if [ "$(cksum < "$SCRIPT_DIR/deploy.sh")" != "$before" ]; then
                echo ""
                echo "[Info] The pull changed deploy.sh; starting it again to run the new version."
                # exec skips the EXIT trap, so clean up what it would have.
                stop_background_jobs
                DEPLOY_WIZARD_RESTARTED=1 exec "$BASH" "$SCRIPT_DIR/deploy.sh"
            fi
        fi
        echo ""
    fi

    resolve_deploy_sha || exit 1
    RELEASE_DIFF_URL="https://github.com/internetarchive/openlibrary/compare/$LATEST_TAG...$DEPLOY_SHA"
    echo ""

    # Start the olbase image build before the announcement so it builds during the
    # announcement and olsystem deploy. Without gh, it has to be started by hand.
    # If olbase has already built this commit, warm the nexus cache during those steps instead.
    if check_olbase_image_built; then
        start_nexus_warm_early
    else
        request_olbase_build
    fi
    echo ""

    until preflight_checks; do
        pause "Press Enter to retry..."
    done
    PREFLIGHT_PASSED=1
    echo ""

    # Announce the deploy
    if [ -z "$LATEST_TAG" ]; then
        echo "$(yellow "[Warning] Couldn't get the latest release from GitHub, so the links below are missing it. Fix them before posting.")"
    fi
    slack_message "[Now] Announce deploy to #openlibrary-g, #openlibrary, and #open-librarians-g:" "Open Library is in the process of deploying its weekly release.

See what's changed: $RELEASE_DIFF_URL
PRs going out: $RELEASE_MERGED_PRS_URL"
    echo ""

    # Deploy olsystem
    echo "[Next] Run olsystem deploy (~2m30 as of 2024-12-06):"
    echo "time SERVER_SUFFIX='$SERVER_SUFFIX' ./scripts/deployment/deploy.sh olsystem"
    ask answer Y "$(bold "[Now] Run olsystem deploy now? [Y/n]...")"
    if [[ "$answer" =~ ^[Yy]$ ]]; then
        # deploy_olsystem gates on `nginx -t` itself; see check_nginx_config.
        time deploy_olsystem
    fi
    echo ""

    wait_for_olbase_image
    start_nexus_warm_early
    echo ""

    # Y = run every step with its default; p = pick the steps individually.
    ask answer Y "$(bold "[Now] Run openlibrary deploy? [Y/n/p]...")"
    if [[ "$answer" =~ ^[YyPp]$ ]]; then
        if [[ "$answer" =~ ^[Pp]$ ]]; then
            ask step_answer Y "$(bold "[Now] Transfer codebase to servers? [Y/n]...")"
            if [[ "$step_answer" =~ ^[Nn]$ ]]; then
                SKIP_OL_TRANSFER_CODE=1
            fi

            ask step_answer Y "$(bold "[Now] Deploy Docker Images? [Y/n]...")"
            if [[ "$step_answer" =~ ^[Nn]$ ]]; then
                SKIP_OL_TRANSFER_IMAGES=1
            fi

            ask step_answer Y "$(bold "[Now] Tag deploy? [Y/n]...")"
            if [[ "$step_answer" =~ ^[Yy]$ ]]; then
                TAG_DEPLOY=1
            fi
        else
            # Full deploy. TAG_DEPLOY must be set explicitly here: it is otherwise
            # only ever set by the "Tag deploy?" sub-prompt above, so without this
            # line tagging silently stops happening while the deploy still reports
            # success.
            TAG_DEPLOY=1
        fi

        time deploy_openlibrary
        echo ""
        time check_servers_in_sync
        echo ""
    else
        ask answer Y "$(bold "[Now] Check if servers in sync? [Y/n]...")"
        if [[ "$answer" =~ ^[Yy]$ ]]; then
            time check_servers_in_sync
            echo ""
        fi
    fi

    # Kubernetes serves all of openlibrary.org's traffic, so the VMs restart while
    # its pods roll out instead of waiting for them.
    local k8s_pushed="" k8s_failed=""
    ask answer Y "$(bold "[Now] Deploy to Kubernetes? [Y/n]...")"
    if [[ "$answer" =~ ^[Yy]$ ]]; then
        # The braces keep `time` the bash keyword: bash 3.2 (macOS's /bin/bash) reads `if time`
        # as /usr/bin/time, which can't run a shell function.
        if { time deploy_k8s "" --push; }; then
            k8s_pushed=1
        else
            k8s_failed=1
            echo "$(yellow "[Warning] The Kubernetes step didn't finish (see above); \`deploy.sh k8s ${DEPLOY_SHA:-<sha>}\` runs it again.")"
        fi
        echo ""
    fi

    if [ -n "$k8s_pushed" ]; then
        time recreate_services
        echo ""
        if ! { time deploy_k8s "" --watch; }; then
            k8s_failed=1
            echo "$(yellow "[Warning] The Kubernetes rollout check didn't finish (see above); \`deploy.sh k8s ${DEPLOY_SHA:-<sha>} --watch\` runs it again.")"
        fi
        echo ""
    else
        ask answer N "$(bold "[Now] Restart services? [N/y]...")"
        if [[ "$answer" =~ ^[Yy]$ ]]; then
            time recreate_services
            echo ""
        fi
    fi

    ask answer N "$(bold "[Now] Create and announce release? [N/y]...")"
    if [[ "$answer" =~ ^[Yy]$ ]]; then
        time tag_release
        read -p "Press Enter to continue..."

        slack_message "[Now] Deploy complete, announce in #openlibrary-g, #openlibrary, and #open-librarians-g:" "The Open Library weekly deploy is now complete. See changes here: https://github.com/internetarchive/openlibrary/releases/tag/$LATEST_TAG_NAME. Please respond in this thread if anything seems broken or delightful!"
    fi

    # An unattended deploy is often checked only by its exit status, and the warnings
    # above don't change it.
    if [ -n "$AUTO" ] && [ -n "$k8s_failed" ]; then
        echo "$(red "[Error] The unattended deploy didn't finish on Kubernetes (see the warnings above).")"
        clean_exit
    fi
}

# See deployment documentation at https://github.com/internetarchive/olsystem/wiki/Deployments
if [ "$1" == "olsystem" ]; then
    deploy_olsystem
elif [ "$1" == "openlibrary" ]; then
    deploy_openlibrary
    if [ "$2" == "--review" ]; then
        check_servers_in_sync
    fi
elif [ "$1" == "images" ]; then
    deploy_images $2
elif [ "$1" == "preflight" ]; then
    preflight_checks
elif [ "$1" == "warm" ]; then
    if ! check_olbase_image_built; then
        echo "Not warming: olbase hasn't built the commit a deploy now would ship."
        exit 1
    fi
    start_nexus_warm "$OLBASE_DIGEST"
    wait_nexus_warm
elif [ "$1" == "tag" ]; then
    tag_deploy
elif [ "$1" == "k8s" ]; then
    deploy_k8s_command "${@:2}"
elif [ "$1" == "review" ]; then
    check_servers_in_sync
elif [ "$1" == "rebuild" ]; then
    recreate_services
elif [ "$1" == "prune" ]; then
    if [ "$2" == "--all" ]; then
        prune_docker image builder
    else
        prune_docker image
    fi
elif [ "$1" == "check_server_storage" ]; then
    check_server_storage
elif [ "$1" == "reset" ]; then
    reset_hard
elif [ "$1" == "" ] || [ "$1" == "auto" ]; then
    deploy_wizard
else
    echo "Usage: $0 [auto|olsystem|openlibrary|review|prune|rebuild|images|preflight|warm|check_server_storage|k8s [sha] [--push|--watch]]"
    echo "e.g: time SERVER_SUFFIX='.us.archive.org' ./scripts/deployment/deploy.sh [command]"
    echo "No command runs the deploy wizard; auto runs it unattended, with every default and no announcements."
    echo "Env vars: SKIP_OL_TRANSFER_CODE=1  skip SCP+git-init+prune step"
    echo "          SKIP_OL_TRANSFER_IMAGES=1 skip docker image pull step"
    echo "          TAG_DEPLOY=1              tag this commit as the deploy (set automatically by wizard)"
    echo "          SKIP_NGINX_CHECK=1        skip the \`nginx -t\` test run after the olsystem deploy"
    echo "          DEPLOY_SHA=<full sha>     deploy this commit and its olbase image instead of master's head"
    exit 1
fi

# In all cases, cleanup upon success
if [ -d "$DEPLOY_DIR" ]; then
    cleanup "$DEPLOY_DIR"
fi
