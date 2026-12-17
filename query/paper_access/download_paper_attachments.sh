#!/usr/bin/env bash

set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROJECT_DIR=""
MAX_RECORDS=""
INCLUDE_IMAGES=0
INCLUDE_XML_GRAPHICS=0
RUN_PARSE=0
SKIP_EUROPEPMC=0
SKIP_S3=0
SKIP_BROWSER=0

usage() {
    cat <<'EOF'
统一获取论文附件：PMC OA package → Europe PMC → PMC OA S3 → PMC 网页浏览器。

用法：
  bash query/paper_access/download_paper_attachments.sh --project PROJECT [选项]

选项：
  --project DIR              CellCurator 数据项目目录（必需）
  --max-records N            每个 fallback 最多处理 N 篇，适合小规模测试
  --include-images           PMC S3 阶段同时下载图片
  --include-xml-graphics     PMC S3 XML fallback 同时下载正文图片
  --parse                    下载后运行 paper_attachment_parser.py
  --skip-europepmc           跳过 Europe PMC fallback
  --skip-s3                  跳过 PMC OA S3 fallback
  --skip-browser             跳过 PMC 网页浏览器 fallback
  -h, --help                 显示帮助

浏览器环境变量：
  PMC_BROWSER_PATH           Chrome/Chromium 可执行文件路径
  PMC_BROWSER_HEADLESS=1     无头模式，服务器环境建议设置为 1
  PMC_BROWSER_PROXY          可选代理，例如 http://127.0.0.1:10808

示例：
  export PMC_BROWSER_PATH=/gpfs/hybrid/zzh/tools/playwright-browsers/chromium-1259/chrome-linux64/chrome
  export PMC_BROWSER_HEADLESS=1
  bash query/paper_access/download_paper_attachments.sh \
    --project data_projects/v5_1109 --max-records 1

  bash query/paper_access/download_paper_attachments.sh \
    --project data_projects/v5_1109 --parse
EOF
}

die() {
    echo "错误：$*" >&2
    exit 2
}

require_positive_integer() {
    [[ "$1" =~ ^[1-9][0-9]*$ ]] || die "--max-records 必须是正整数：$1"
}

while (($# > 0)); do
    case "$1" in
        --project)
            (($# >= 2)) || die "--project 缺少参数"
            PROJECT_DIR="$2"
            shift 2
            ;;
        --max-records)
            (($# >= 2)) || die "--max-records 缺少参数"
            require_positive_integer "$2"
            MAX_RECORDS="$2"
            shift 2
            ;;
        --include-images)
            INCLUDE_IMAGES=1
            shift
            ;;
        --include-xml-graphics)
            INCLUDE_XML_GRAPHICS=1
            shift
            ;;
        --parse)
            RUN_PARSE=1
            shift
            ;;
        --skip-europepmc)
            SKIP_EUROPEPMC=1
            shift
            ;;
        --skip-s3)
            SKIP_S3=1
            shift
            ;;
        --skip-browser)
            SKIP_BROWSER=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "未知参数：$1；使用 --help 查看帮助"
            ;;
    esac
done

[[ -n "$PROJECT_DIR" ]] || die "必须指定 --project"
if [[ "$PROJECT_DIR" != /* ]]; then
    PROJECT_DIR="$ROOT_DIR/$PROJECT_DIR"
fi
PROJECT_DIR="$(cd "$PROJECT_DIR" 2>/dev/null && pwd)" || die "项目目录不存在：$PROJECT_DIR"

cd "$ROOT_DIR"

run_stage() {
    local name="$1"
    shift
    echo
    echo "========== $name =========="
    uv run python "$@"
}

echo "CellCurator 论文附件统一下载"
echo "项目目录：$PROJECT_DIR"
echo "代码目录：$ROOT_DIR"

run_stage "1/5 查询 PMID → PMCID/OA 信息" \
    query/paper_access/pmc_query.py --project "$PROJECT_DIR"

run_stage "2/5 PMC OA package" \
    query/paper_access/paper_attachment_downloader.py --project "$PROJECT_DIR"

if ((SKIP_EUROPEPMC == 0)); then
    EUROPE_ARGS=(--project "$PROJECT_DIR")
    [[ -n "$MAX_RECORDS" ]] && EUROPE_ARGS+=(--max-records "$MAX_RECORDS")
    run_stage "3/5 Europe PMC fallback" \
        query/paper_access/europepmc_attachment_downloader.py "${EUROPE_ARGS[@]}"
else
    echo
    echo "========== 3/5 Europe PMC fallback：跳过 =========="
fi

if ((SKIP_S3 == 0)); then
    S3_ARGS=(--project "$PROJECT_DIR")
    [[ -n "$MAX_RECORDS" ]] && S3_ARGS+=(--max-records "$MAX_RECORDS")
    ((INCLUDE_IMAGES)) && S3_ARGS+=(--include-images)
    ((INCLUDE_XML_GRAPHICS)) && S3_ARGS+=(--include-xml-graphics)
    run_stage "4/5 PMC OA S3 fallback" \
        query/paper_access/pmc_s3_attachment_downloader.py "${S3_ARGS[@]}"
else
    echo
    echo "========== 4/5 PMC OA S3 fallback：跳过 =========="
fi

if ((SKIP_BROWSER == 0)); then
    BROWSER_ARGS=(--project "$PROJECT_DIR")
    [[ -n "$MAX_RECORDS" ]] && BROWSER_ARGS+=(--max-records "$MAX_RECORDS")
    run_stage "5/5 PMC 网页浏览器 fallback" \
        query/paper_access/pmc_browser_attachment_downloader.py "${BROWSER_ARGS[@]}"
else
    echo
    echo "========== 5/5 PMC 网页浏览器 fallback：跳过 =========="
fi

if ((RUN_PARSE)); then
    run_stage "附件表格解析" \
        query/paper_access/paper_attachment_parser.py --project "$PROJECT_DIR"
fi

echo
echo "完成。统一附件清单：$PROJECT_DIR/cache/paper_attachments.json"
if ((RUN_PARSE)); then
    echo "解析结果：$PROJECT_DIR/cache/paper_evidence.jsonl"
fi