#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# run_parallel.sh  —  parallel weekly invoice extraction for a full month
#
# Usage:
#   bash run_parallel.sh [YEAR] [MONTH]
#
# Examples:
#   bash run_parallel.sh              # current month/year
#   bash run_parallel.sh 2026 3       # March 2026
# ─────────────────────────────────────────────────────────────────────────────

set -euo pipefail

YEAR=${1:-$(date +%Y)}
MONTH=${2:-$(date +%-m)}

# Zero-pad month for date strings
M=$(printf "%02d" "$MONTH")

OUTPUT="./reports"
CHUNKS="$OUTPUT/chunks"
LOGS="./logs"

mkdir -p "$CHUNKS/w1" "$CHUNKS/w2" "$CHUNKS/w3" "$CHUNKS/w4" "$LOGS"

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Parallel Invoice Extraction — $YEAR-$M"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Chunks   : $CHUNKS"
echo "  Logs     : $LOGS"
echo ""
echo "  Launching 4 parallel processes …"
echo ""

START_TIME=$SECONDS

# ── Week 1: days 1–7 ──────────────────────────────────────────────────────────
python main.py \
    --start-date "$YEAR-$M-01" --end-date "$YEAR-$M-07" \
    --output "$CHUNKS/w1" \
    > "$LOGS/w1_${YEAR}${M}.log" 2>&1 &
P1=$!

# ── Week 2: days 8–14 ─────────────────────────────────────────────────────────
python main.py \
    --start-date "$YEAR-$M-08" --end-date "$YEAR-$M-14" \
    --output "$CHUNKS/w2" \
    > "$LOGS/w2_${YEAR}${M}.log" 2>&1 &
P2=$!

# ── Week 3: days 15–21 ────────────────────────────────────────────────────────
python main.py \
    --start-date "$YEAR-$M-15" --end-date "$YEAR-$M-21" \
    --output "$CHUNKS/w3" \
    > "$LOGS/w3_${YEAR}${M}.log" 2>&1 &
P3=$!

# ── Week 4: days 22–31 (IMAP handles months shorter than 31 days) ─────────────
python main.py \
    --start-date "$YEAR-$M-22" --end-date "$YEAR-$M-31" \
    --output "$CHUNKS/w4" \
    > "$LOGS/w4_${YEAR}${M}.log" 2>&1 &
P4=$!

# ── Wait for all chunks ────────────────────────────────────────────────────────
FAILED=0

wait $P1 && echo "  ✓ Week 1 (01–07) done" || { echo "  ✗ Week 1 failed — see $LOGS/w1_${YEAR}${M}.log"; FAILED=$((FAILED+1)); }
wait $P2 && echo "  ✓ Week 2 (08–14) done" || { echo "  ✗ Week 2 failed — see $LOGS/w2_${YEAR}${M}.log"; FAILED=$((FAILED+1)); }
wait $P3 && echo "  ✓ Week 3 (15–21) done" || { echo "  ✗ Week 3 failed — see $LOGS/w3_${YEAR}${M}.log"; FAILED=$((FAILED+1)); }
wait $P4 && echo "  ✓ Week 4 (22–31) done" || { echo "  ✗ Week 4 failed — see $LOGS/w4_${YEAR}${M}.log"; FAILED=$((FAILED+1)); }

ELAPSED=$((SECONDS - START_TIME))

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

if [ "$FAILED" -eq 0 ]; then
    echo "  All chunks complete in ${ELAPSED}s"
    echo "  Weekly reports → $CHUNKS"
    echo ""
    echo "  Running combined monthly report …"
    python report_range.py \
        --from-month "$MONTH" --from-year "$YEAR" \
        --to-month   "$MONTH" --to-year   "$YEAR" \
        --output "$OUTPUT"
    echo "  Combined report → $OUTPUT"
else
    echo "  $FAILED chunk(s) failed. Check logs in $LOGS/"
    exit 1
fi

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
