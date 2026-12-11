#!/usr/bin/env bash
# Kiem tra nhanh suc khoe he thong. Thoat 0 neu moi thu on, 1 neu co loi.  Dung: bash healthcheck.sh [thu-muc-cai-dat]
DIR="${1:-/opt/magiclink-ai}"
PORT="$(grep -E '^port *=' "$DIR/config.toml" 2>/dev/null | head -1 | sed 's/[^0-9]//g')"
PORT="${PORT:-8765}"
fail=0
ok()  { printf '  [OK]  %s\n' "$1"; }
bad() { printf '  [LOI] %s\n' "$1"; fail=1; }

echo "== Dich vu =="
systemctl is-active --quiet magiclink && ok "magiclink dang chay" || bad "magiclink KHONG chay (xem: journalctl -u magiclink -n 50)"
systemctl is-active --quiet ollama && ok "ollama dang chay" || bad "ollama KHONG chay"

echo "== Ung dung =="
code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:${PORT}/login" || true)"
[ "$code" = "200" ] && ok "trang dang nhap tra ve 200 (cong ${PORT})" || bad "trang dang nhap tra ve '${code}'"

echo "== Mo hinh AI =="
tags="$(curl -s --max-time 5 http://127.0.0.1:11434/api/tags || true)"
for m in qwen2.5:7b bge-m3; do
  echo "$tags" | grep -q "\"$m" && ok "da tai mo hinh $m" || bad "thieu mo hinh $m (ollama pull $m)"
done
if command -v nvidia-smi >/dev/null 2>&1; then
  ok "GPU: $(nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader | head -1)"
  command -v ollama >/dev/null && ollama ps 2>/dev/null | sed 's/^/        /'
else
  bad "khong thay nvidia-smi (chua cai driver NVIDIA?)"
fi

echo "== Du lieu & sao luu =="
df -h "$DIR" | tail -1 | awk '{printf "  [..]  o dia: %s / %s da dung (%s)\n",$3,$2,$5}'
last="$(ls -1t "$DIR"/backups/magiclink_*.mlbak 2>/dev/null | head -1)"
if [ -n "$last" ]; then
  age=$(( ( $(date +%s) - $(stat -c %Y "$last") ) / 3600 ))
  [ "$age" -le 30 ] && ok "ban sao luu moi nhat cach ${age} gio: $(basename "$last")" || bad "ban sao luu moi nhat da ${age} gio ($(basename "$last"))"
else
  bad "chua co ban sao luu nao (tu dong luc 02:00, hoac bam 'Sao luu ngay' trong Cai dat > Sao luu)"
fi
[ -f "$DIR/backup.key" ] && ok "co khoa sao luu (nho chep ra noi an toan)" || bad "chua co backup.key"

[ "$fail" = 0 ] && echo "TAT CA ON" || echo "CO LOI - xem cac dong [LOI]"
exit "$fail"
