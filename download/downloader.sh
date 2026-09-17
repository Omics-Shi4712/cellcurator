#!/usr/bin/env bash
set -euo pipefail

INPUT=""
PROJECT_DIR=""
OUTPUT_DIR=""
DRY_RUN=false
DEMO=false
JOBS=10

usage() { echo "Usage: $0 --project-dir <dir> --output-dir <dir> [--dry-run] [--demo] [--jobs <n>]"; exit 1; }

while [[ $# -gt 0 ]]; do
    case $1 in
        --project-dir)  PROJECT_DIR="$2"; shift 2 ;;
        --output-dir)   OUTPUT_DIR="$2"; shift 2 ;;
        --dry-run)      DRY_RUN=true;      shift ;;
        --demo)         DEMO=true;         shift ;;
        --jobs)         JOBS="$2";         shift 2 ;;
        *)              usage ;;
    esac
done

[[ -z "$PROJECT_DIR" || -z "$OUTPUT_DIR" ]] && usage

LINKS_CSV="${PROJECT_DIR}/output/download_links.csv"
DOWNLOAD_DIR="$OUTPUT_DIR"
LOG_DIR="${DOWNLOAD_DIR}/logs"
mkdir -p "$LOG_DIR"
RUN_TS=$(date '+%Y%m%d_%H%M%S')
LOG_FILE="${LOG_DIR}/download_${RUN_TS}.log"
FAILED_LOG="${LOG_DIR}/failed_${RUN_TS}.log"
ln -sf "$(basename "$LOG_FILE")" "${LOG_DIR}/latest.log"
ln -sf "$(basename "$FAILED_LOG")" "${LOG_DIR}/latest_failed.log"

echo "[$(date '+%Y-%m-%d %H:%M:%S')] === run start: project-dir=${PROJECT_DIR} jobs=${JOBS} ===" > "$LOG_FILE"
# Dedicated log of files that failed to download. Tab-separated: gse_id, fname, local_size, validation_status, url
printf 'gse_id\tfname\tlocal_size\tvalidation_status\turl\n' > "$FAILED_LOG"

[[ -f "$LINKS_CSV" ]] || { echo "[ERROR] missing links CSV: $LINKS_CSV" | tee -a "$LOG_FILE"; exit 1; }
echo "[$(date '+%Y-%m-%d %H:%M:%S')] links csv: $LINKS_CSV" >> "$LOG_FILE"
echo "[$(date '+%Y-%m-%d %H:%M:%S')] output dir: $DOWNLOAD_DIR" >> "$LOG_FILE"

total=$(tail -n +2 "$LINKS_CSV" | awk -F',' '{
    if ((NF >= 5 && $5 != "") || (NF >= 4 && $4 != "")) c++
} END { print c + 0 }')
$DEMO && total=2

PROGRESS_STATE="${LOG_DIR}/.download_progress.$$"
PROGRESS_LOCK="${PROGRESS_STATE}.lock"
PROGRESS_START=$(date +%s)
printf "0 0 0 0\n" > "$PROGRESS_STATE"

_progress_update() {
    local result="$1" done ok pending failed filled empty bar elapsed percent
    (
        flock 202
        read -r done ok pending failed < "$PROGRESS_STATE"
        case "$result" in
            ok)      ok=$((ok + 1)) ;;
            pending) pending=$((pending + 1)) ;;
            failed)  failed=$((failed + 1)) ;;
        esac
        done=$((done + 1))
        printf "%s %s %s %s\n" "$done" "$ok" "$pending" "$failed" > "$PROGRESS_STATE"

        if [[ -t 2 ]]; then
            if (( total > 0 )); then
                percent=$((done * 100 / total))
                filled=$((done * 30 / total))
            else
                percent=100
                filled=30
            fi
            (( filled > 30 )) && filled=30
            empty=$((30 - filled))
            bar="$(printf "%*s" "$filled" "" | tr " " "#")"
            bar+="$(printf "%*s" "$empty" "")"
            elapsed=$(( $(date +%s) - PROGRESS_START ))
            printf "\rDownloading [%s] %3d%% %d/%d ok=%d pending=%d failed=%d elapsed=%ss" \
                "$bar" "$percent" "$done" "$total" "$ok" "$pending" "$failed" "$elapsed" >&2
        fi
    ) 202>"$PROGRESS_LOCK"
}

export -f _progress_update
export PROGRESS_STATE PROGRESS_LOCK PROGRESS_START total
trap "rm -f \"$PROGRESS_STATE\" \"$PROGRESS_LOCK\"" EXIT

_csv_file_url() {
    # Support both old 4-column CSVs (file_url in $4) and new 5-column CSVs
    # (source_url in $4, file_url in $5).
    local line="$1"
    awk -F',' '{
        if (NF >= 5 && $5 != "") { print $5; }
        else if (NF >= 4) { print $4; }
    }' <<<"$line"
}

if $DRY_RUN; then
    tail -n +2 "$LINKS_CSV" | awk -F',' -v n="$total" '{
        if ((NF >= 5 && $5 != "") || (NF >= 4 && $4 != "")) {
            ++c;
            if (c <= n) {
                url = (NF >= 5 && $5 != "") ? $5 : $4;
                print $1 "\t" url;
            }
        }
    }' | while IFS=$'\t' read -r gse_id url; do
        url="${url//$'\r'/}"
        [[ -z "$url" ]] && continue
        case "$url" in
            ftp://ftp.ncbi.nlm.nih.gov/*)
                url="https://ftp.ncbi.nlm.nih.gov/${url#ftp://ftp.ncbi.nlm.nih.gov/}"
                ;;
        esac
        echo "[dry-run] wget -c -P \"${DOWNLOAD_DIR}/${gse_id}\" \"$url\""
    done
else
    # rebuild pending list from all links — wget -c handles already-downloaded files natively
    find "$DOWNLOAD_DIR" -name '.pending' -delete 2>/dev/null || true
    tail -n +2 "$LINKS_CSV" \
        | awk -F',' -v n="$total" '{
            if ((NF >= 5 && $5 != "") || (NF >= 4 && $4 != "")) {
                ++c;
                if (c <= n) {
                    url = (NF >= 5 && $5 != "") ? $5 : $4;
                    print $1 "\t" url;
                }
            }
        }' \
        | while IFS=$'\t' read -r gse_id url; do
            url="${url//$'\r'/}"
            [[ -z "$url" ]] && continue
            fname="$(basename "$url")"
            dest="${DOWNLOAD_DIR}/${gse_id}"
            mkdir -p "$dest"
            echo "$fname" >> "${dest}/.pending"
          done

    _validate_file() {
        local file="$1" fname="$2"
        [[ -s "$file" ]] || return 1

        case "$fname" in
            *.tar.gz|*.tgz)
                tar -tzf "$file" >/dev/null 2>&1
                ;;
            *.gz)
                gzip -t "$file" >/dev/null 2>&1
                ;;
            *.h5|*.hdf5)
                if command -v h5dump >/dev/null 2>&1; then
                    h5dump -H "$file" >/dev/null 2>&1
                else
                    return 0
                fi
                ;;
            *)
                return 0
                ;;
        esac
    }

    _normalize_url() {
        local url="$1"
        case "$url" in
            ftp://ftp.ncbi.nlm.nih.gov/*)
                printf 'https://ftp.ncbi.nlm.nih.gov/%s\n' "${url#ftp://ftp.ncbi.nlm.nih.gov/}"
                ;;
            *)
                printf '%s\n' "$url"
                ;;
        esac
    }

    _remote_size() {
        local url="$1"
        wget --spider -S "$url" 2>&1 \
            | awk '
                BEGIN { size = "" }
                /Content-Length:/ { size = $2; gsub("\r", "", size); print size; exit }
                /^[[:space:]]*213[[:space:]][0-9]+/ { print $2; exit }
            '
    }

    _file_size_mtime() {
        local file="$1"
        stat -c '%s	%Y' "$file" 2>/dev/null
    }

    _verified_path() {
        local dest="$1" fname="$2"
        printf '%s/.verified/%s.ok\n' "$dest" "$fname"
    }

    _has_verified_marker() {
        local dest="$1" fname="$2" file="$3" url="$4"
        local marker size mtime marker_url marker_size marker_mtime
        marker="$(_verified_path "$dest" "$fname")"
        [[ -f "$marker" && -f "$file" ]] || return 1
        read -r size mtime < <(_file_size_mtime "$file")
        marker_url=$(awk -F'\t' '$1 == "url" {print $2}' "$marker")
        marker_size=$(awk -F'\t' '$1 == "size" {print $2}' "$marker")
        marker_mtime=$(awk -F'\t' '$1 == "mtime" {print $2}' "$marker")
        [[ "$marker_url" == "$url" && "$marker_size" == "$size" && "$marker_mtime" == "$mtime" ]]
    }

    _write_verified_marker() {
        local dest="$1" fname="$2" file="$3" url="$4"
        local marker size mtime
        [[ -f "$file" ]] || return 1
        read -r size mtime < <(_file_size_mtime "$file")
        mkdir -p "${dest}/.verified"
        marker="$(_verified_path "$dest" "$fname")"
        {
            printf 'url\t%s\n' "$url"
            printf 'size\t%s\n' "$size"
            printf 'mtime\t%s\n' "$mtime"
            printf 'verified_at\t%s\n' "$(date '+%Y-%m-%d %H:%M:%S')"
        } > "$marker"
    }

    _mark_success() {
        local gse_id="$1" fname="$2" pending="$3"
        (
            flock 200
            awk -v f="$fname" '$0 != f' "$pending" > "${pending}.tmp" && mv "${pending}.tmp" "$pending"
            if [[ ! -s "$pending" ]]; then
                echo "$(date '+%Y-%m-%d %H:%M:%S')" > "${DOWNLOAD_DIR}/${gse_id}/DOWNLOAD_COMPLETE"
                echo "[$(date '+%Y-%m-%d %H:%M:%S')] COMPLETE: ${gse_id}" >> "$LOG_FILE"
            fi
        ) 200>"${pending}.lock"
    }

    _record_failure() {
        local gse_id="$1" fname="$2" file="$3" validation_status="$4" url="$5"
        local local_size
        local_size=$(stat -c%s "$file" 2>/dev/null || echo 0)
        echo "[$(date '+%Y-%m-%d %H:%M:%S')] ERROR (local=${local_size} validation=${validation_status}): $url" >> "$LOG_FILE"
        (
            flock 201
            printf '%s\t%s\t%s\t%s\t%s\n' "$gse_id" "$fname" "$local_size" "$validation_status" "$url" >> "$FAILED_LOG"
        ) 201>"${FAILED_LOG}.lock"
    }

    _full_redownload() {
        local gse_id="$1" url="$2" dest="$3" fname="$4" reason="$5"
        local file="${dest}/${fname}"
        local marker
        local bad="${file}.bad.$(date '+%Y%m%d_%H%M%S').$$"
        local status
        marker="$(_verified_path "$dest" "$fname")"

        if [[ -e "$file" ]]; then
            rm -f "$marker"
            mv "$file" "$bad"
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] moved invalid local file to ${bad} (${reason})" >> "$LOG_FILE"
        fi

        echo "[$(date '+%Y-%m-%d %H:%M:%S')] wget full: $url -> $file" >> "$LOG_FILE"
        set +e
        wget -q -O "$file" "$url" >> "$LOG_FILE" 2>&1
        status=$?
        set -e

        if [[ $status -eq 0 ]] && _validate_file "$file" "$fname"; then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] OK (full redownload, format verified): $url" >> "$LOG_FILE"
            return 0
        fi

        _record_failure "$gse_id" "$fname" "$file" "failed_after_full_redownload" "$url"
        return 1
    }

    _download_one() {
        local gse_id="$1" url="$2"
        local dest="${DOWNLOAD_DIR}/${gse_id}"
        local pending="${dest}/.pending"
        local fname file status local_size remote_size
        url="$(_normalize_url "$url")"
        fname="$(basename "$url")"
        file="${dest}/${fname}"

        if _has_verified_marker "$dest" "$fname" "$file" "$url"; then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] OK (verified marker): $url" >> "$LOG_FILE"
            _mark_success "$gse_id" "$fname" "$pending"
            _progress_update ok
            return 0
        fi

        if _validate_file "$file" "$fname"; then
            _write_verified_marker "$dest" "$fname" "$file" "$url"
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] OK (existing file, format verified): $url" >> "$LOG_FILE"
            _mark_success "$gse_id" "$fname" "$pending"
            _progress_update ok
            return 0
        fi

        echo "[$(date '+%Y-%m-%d %H:%M:%S')] wget -c: $url -> $dest" >> "$LOG_FILE"
        set +e
        wget -q -c -P "$dest" "$url" >> "$LOG_FILE" 2>&1
        status=$?
        set -e

        if _validate_file "$file" "$fname"; then
            if [[ $status -ne 0 ]]; then
                echo "[$(date '+%Y-%m-%d %H:%M:%S')] OK (wget exit $status, format verified): $url" >> "$LOG_FILE"
            else
                echo "[$(date '+%Y-%m-%d %H:%M:%S')] OK (wget exit 0, format verified): $url" >> "$LOG_FILE"
            fi
            _write_verified_marker "$dest" "$fname" "$file" "$url"
            _mark_success "$gse_id" "$fname" "$pending"
            _progress_update ok
            return 0
        fi

        local_size=$(stat -c%s "$file" 2>/dev/null || echo 0)
        remote_size="$(_remote_size "$url" || true)"
        if [[ $status -eq 0 ]]; then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] WARN (wget exit 0 but validation failed, local=${local_size}); retry full download: $url" >> "$LOG_FILE"
            if _full_redownload "$gse_id" "$url" "$dest" "$fname" "wget_ok_validation_failed"; then
                _write_verified_marker "$dest" "$fname" "$file" "$url"
                _mark_success "$gse_id" "$fname" "$pending"
                _progress_update ok
            else
                _progress_update failed
            fi
        elif [[ "$remote_size" =~ ^[0-9]+$ && "$local_size" -ge "$remote_size" && "$local_size" -gt 0 ]]; then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] WARN (wget exit $status, local=${local_size}, remote=${remote_size}, validation failed); retry full download: $url" >> "$LOG_FILE"
            if _full_redownload "$gse_id" "$url" "$dest" "$fname" "invalid_complete_or_oversized"; then
                _write_verified_marker "$dest" "$fname" "$file" "$url"
                _mark_success "$gse_id" "$fname" "$pending"
                _progress_update ok
            else
                _progress_update failed
            fi
        else
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] PENDING (wget exit $status, local=${local_size}, remote=${remote_size:-unknown}, validation failed): $url" >> "$LOG_FILE"
            _progress_update pending
        fi
        return 0
    }
    export -f _validate_file _normalize_url _remote_size _file_size_mtime _verified_path _has_verified_marker _write_verified_marker _mark_success _record_failure _full_redownload _download_one
    export DOWNLOAD_DIR LOG_FILE FAILED_LOG

    tail -n +2 "$LINKS_CSV" \
        | awk -F',' -v n="$total" '{
            if ((NF >= 5 && $5 != "") || (NF >= 4 && $4 != "")) {
                ++c;
                if (c <= n) {
                    url = (NF >= 5 && $5 != "") ? $5 : $4;
                    print $1 "\t" url;
                }
            }
        }' \
        | while IFS=$'\t' read -r gse_id url; do
            url="${url//$'\r'/}"
            [[ -z "$url" ]] && continue
            printf '%s\n%s\n' "$gse_id" "$url"
          done \
        | xargs -P "$JOBS" -n2 bash -c '_download_one "$1" "$2"' _
fi
if [[ -t 2 && "$DRY_RUN" == false ]]; then
    printf "\n" >&2
fi
echo "Done. $total files processed with $JOBS parallel jobs."
echo "[$(date '+%Y-%m-%d %H:%M:%S')] === run end: total=${total} ===" >> "$LOG_FILE"

# Report failures (header line is always present, so >1 line means real failures).
n_failed=$(($(wc -l < "$FAILED_LOG") - 1))
if [[ $n_failed -gt 0 ]]; then
    echo "[WARN] ${n_failed} file(s) failed — see ${FAILED_LOG}"
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] === ${n_failed} failed file(s) logged to $(basename "$FAILED_LOG") ===" >> "$LOG_FILE"
else
    echo "No failed files."
    rm -f "$FAILED_LOG" "${LOG_DIR}/latest_failed.log"
fi
rm -f "${FAILED_LOG}.lock"
