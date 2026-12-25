#!/usr/bin/env bash
# How backup-dev.sh identifies the volumes it copies, with every docker call
# faked: labelled volumes, unlabelled ones, and each case it must refuse.
# backup-restore-test.sh covers the same script against a real Docker.

set -euo pipefail

readonly SCRIPT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/backup-dev.sh
readonly TMP_ROOT=$(mktemp -d)
readonly ALL=(git_repos minio_data zitadel_data redis_data postgres_data)
trap 'rm -rf -- "$TMP_ROOT"' EXIT

failures=0
pass() { printf 'ok - %s\n' "$1"; }
fail() {
    printf 'not ok - %s\n' "$1" >&2
    [[ ! -s $STATE/output ]] || sed 's/^/#   /' "$STATE/output" >&2
    return 1
}

# The fake keeps its world in $FAKE_STATE:
#   volumes  one "<name>|<project label>|<volume label>" line per volume
#   mounts   one volume name per line, mounted by the project's containers
#   calls    every docker command line, in order
mkdir -p "$TMP_ROOT/bin"
cat >"$TMP_ROOT/bin/docker" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
line=$*
printf '%s\n' "${line//$'\n'/ }" >>"$FAKE_STATE/calls"
unexpected() { printf 'unexpected docker call: %s\n' "$*" >&2; exit 99; }
case "$1 $2" in
    'compose --project-directory')
        # Interpolation fails without the revisions, as with the real file.
        : "${ONTOKIT_API_REVISION:?must be set}" "${ONTOKIT_WEB_REVISION:?must be set}"
        shift 3
        case "$*" in
            'ps -aq') printf 'c-postgres\nc-api\n' ;;
            'ps -q '*) printf 'c-%s\n' "$3" ;;
            'stop '* | 'start '*) ;;
            *alembic_version*) printf 'feedfacecafe\n' ;;
            *pg_dumpall*) printf 'SELECT 1;\n' ;;
            *redis-cli*) printf 'OK\n' ;;
            *) unexpected "$@" ;;
        esac ;;
    'inspect --format')
        case "$3" in
            *.Mounts*) cat "$FAKE_STATE/mounts" ;;
            *compose.project*) printf 'ontokit\n' ;;
            *) printf 'sha256:image\n' ;;
        esac ;;
    'image inspect') printf 'abc123\n' ;;
    'volume ls')
        project= volume=
        for arg in "$@"; do
            case "$arg" in
                label=com.docker.compose.project=*) project=${arg##*=} ;;
                label=com.docker.compose.volume=*) volume=${arg##*=} ;;
            esac
        done
        while IFS='|' read -r name p v; do
            [[ $p != "$project" || $v != "$volume" ]] || printf '%s\n' "$name"
        done <"$FAKE_STATE/volumes" ;;
    'volume inspect')
        line=$(grep -F -- "${!#}|" "$FAKE_STATE/volumes" | grep "^${!#}|") ||
            { printf 'Error: no such volume: %s\n' "${!#}" >&2; exit 1; }
        IFS='|' read -r _ p v <<<"$line"
        printf '%s%s\n' "$p" "$v" ;;
    'run --rm')
        for arg in "$@"; do [[ $arg != *:/backup ]] || target=${arg%:/backup}; done
        args=("$@")
        printf 'tar\n' >"$target/${args[-2]}.tar.gz" ;;
    *) unexpected "$@" ;;
esac
EOF
chmod +x "$TMP_ROOT/bin/docker"

# new_world <label|none>: the five volumes, all mounted, with or without labels.
new_world() {
    local volume
    STATE=$(mktemp -d "$TMP_ROOT/world.XXXXXX")
    : >"$STATE/calls"
    for volume in "${ALL[@]}"; do
        if [[ $1 == label ]]; then
            printf 'ontokit_%s|ontokit|%s\n' "$volume" "$volume"
        else
            printf 'ontokit_%s||\n' "$volume"
        fi >>"$STATE/volumes"
        printf 'ontokit_%s\n' "$volume" >>"$STATE/mounts"
    done
}

backup() {
    env -u ONTOKIT_API_REVISION -u ONTOKIT_WEB_REVISION \
        PATH="$TMP_ROOT/bin:$PATH" FAKE_STATE="$STATE" \
        bash "$SCRIPT" "$STATE/backup" --stop-writers >"$STATE/output" 2>&1
}

# expect_refusal <reason> <name>: exit 64, the reason, no output, no side effect.
expect_refusal() {
    local rc=0
    backup || rc=$?
    [[ $rc == 64 ]] || { fail "$2: exit $rc instead of 64"; return; }
    grep -Fq -- "$1" "$STATE/output" || { fail "$2: reason not given"; return; }
    [[ ! -e $STATE/backup ]] || { fail "$2: wrote a backup directory"; return; }
    ! grep -Eq ' stop | exec |^run ' "$STATE/calls" ||
        { fail "$2: touched the stack before refusing"; return; }
    pass "$2"
}

expect_backup() {
    local volume
    backup || { fail "$2: backup failed"; return; }
    for volume in git_repos minio_data zitadel_data redis_data; do
        grep -q -- "-v ontokit_$volume:/source:ro .* sh $volume " "$STATE/calls" ||
            { fail "$2: $volume was not copied from ontokit_$volume"; return; }
    done
    grep -qx "volumes_identified_by_name=$1" "$STATE/backup/MANIFEST" ||
        { fail "$2: MANIFEST does not say how volumes were found"; return; }
    (cd "$STATE/backup" && sha256sum --check --quiet SHA256SUMS) ||
        { fail "$2: checksums do not verify"; return; }
    pass "$2"
}

new_world label
expect_backup none 'labelled volumes are found by label' || failures=1

new_world none
expect_backup 'ontokit_git_repos,ontokit_minio_data,ontokit_zitadel_data,ontokit_redis_data,ontokit_postgres_data' \
    'unlabelled volumes are found by name and recorded' || failures=1

new_world label
sed -i 's/^ontokit_git_repos|.*/ontokit_git_repos||/' "$STATE/volumes"
expect_backup ontokit_git_repos 'only the unlabelled volume is recorded as such' || failures=1

new_world label
printf '%064d\n' 7 >>"$STATE/mounts"
expect_backup none 'an anonymous volume does not block the backup' || failures=1

new_world none
sed -i '/^ontokit_git_repos|/d' "$STATE/volumes"
expect_refusal 'none is named ontokit_git_repos' 'a missing volume is refused' || failures=1

new_world none
sed -i '/^ontokit_redis_data$/d' "$STATE/mounts"
expect_refusal 'ontokit_redis_data is not mounted' \
    'an unlabelled volume the stack does not mount is refused' || failures=1

new_world label
sed -i 's/^ontokit_minio_data$/moved_minio/' "$STATE/mounts"
expect_refusal 'ontokit_minio_data is not mounted' \
    'a stale labelled volume the stack does not mount is refused' || failures=1

new_world none
sed -i 's/^ontokit_git_repos|.*/ontokit_git_repos|other|git_repos/' "$STATE/volumes"
expect_refusal 'carries Compose labels for something else' \
    'a volume labelled for another project is refused' || failures=1

new_world label
printf 'copy_of_repos|ontokit|git_repos\n' >>"$STATE/volumes"
expect_refusal 'exists more than once' 'two volumes with one label are refused' || failures=1

new_world none
printf 'ontokit_uploads||\n' >>"$STATE/volumes"
printf 'ontokit_uploads\n' >>"$STATE/mounts"
expect_refusal 'does not capture: ontokit_uploads' \
    'a mounted volume the backup would miss is refused' || failures=1

exit "$failures"
