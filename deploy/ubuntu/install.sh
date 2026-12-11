#!/usr/bin/env bash
# Cai dat / nang cap Magic Link tren Ubuntu (24.04 / 26.04 LTS), chay bang root:
#   sudo bash deploy/ubuntu/install.sh --lan-cidr 192.168.1.0/24
#
# Tuy chon:
#   --lan-cidr CIDR     mang LAN duoc phep vao cong ung dung (vd 192.168.1.0/24). Bo trong = KHONG mo cong tren UFW
#   --install-dir DIR   thu muc cai (mac dinh /opt/magiclink-ai)
#   --port N            cong ung dung (mac dinh 8765, chi ap dung khi tao config.toml lan dau)
#   --timezone TZ       mui gio (mac dinh Asia/Ho_Chi_Minh; bo lap lich 02:00/08:00 chay theo gio may chu)
#   --with-libreoffice  cai them LibreOffice de xuat PDF tu Excel mau (dat pdf_engine = "libreoffice" trong config)
#   --skip-ollama       khong cai/cau hinh Ollama (da co san hoac cai thu cong)
#   --skip-models       khong tai mo hinh qwen2.5:7b va bge-m3 (tai sau: ollama pull ...)
#   --skip-ufw          khong dong vao tuong lua
#
# Chay lai script la NANG CAP an toan: chi thay ma nguon (app/, scripts/, docs/, deploy/, tests/) va thu vien.
# KHONG bao gio ghi de: data/, skills/, backups/, backup.key, config.toml (ban moi nam o config.toml.new neu khac).
set -euo pipefail

DIR=/opt/magiclink-ai
SVC_USER=magiclink
PORT=8765
TZ_NAME=Asia/Ho_Chi_Minh
LAN_CIDR=""
SKIP_OLLAMA=0; SKIP_MODELS=0; SKIP_UFW=0; WITH_LO=0

while [ $# -gt 0 ]; do
  case "$1" in
    --lan-cidr) LAN_CIDR="${2:?thieu gia tri}"; shift 2;;
    --install-dir) DIR="${2:?thieu gia tri}"; shift 2;;
    --port) PORT="${2:?thieu gia tri}"; shift 2;;
    --timezone) TZ_NAME="${2:?thieu gia tri}"; shift 2;;
    --with-libreoffice) WITH_LO=1; shift;;
    --skip-ollama) SKIP_OLLAMA=1; shift;;
    --skip-models) SKIP_MODELS=1; shift;;
    --skip-ufw) SKIP_UFW=1; shift;;
    -h|--help) sed -n '2,19p' "$0"; exit 0;;
    *) echo "Tuy chon khong hop le: $1"; exit 2;;
  esac
done

say()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[CHU Y]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[LOI]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "Hay chay bang root: sudo bash $0 ..."
[[ "$PORT" =~ ^[0-9]+$ ]] || die "--port phai la so"
if [ -n "$LAN_CIDR" ] && ! [[ "$LAN_CIDR" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}$ ]]; then die "--lan-cidr khong hop le: $LAN_CIDR"; fi
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[ -f "$SRC/app/main.py" ] && [ -f "$SRC/requirements.txt" ] || die "Khong thay ma nguon o $SRC (chay script trong goi MagicLink-Deploy)"
. /etc/os-release 2>/dev/null || true
[ "${ID:-}" = ubuntu ] || warn "He dieu hanh '${PRETTY_NAME:-khong ro}' khong phai Ubuntu; script duoc viet cho Ubuntu."

say "1/9 Cai goi he thong"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
PKGS="python3 python3-venv python3-pip rsync curl ca-certificates fonts-dejavu-core sqlite3 ufw"
[ "$WITH_LO" = 1 ] && PKGS="$PKGS libreoffice-core libreoffice-calc"
# shellcheck disable=SC2086
apt-get install -y $PKGS
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || die "Can Python >= 3.11 (hien co: $(python3 -V))"

say "2/9 Mui gio: $TZ_NAME"
timedatectl set-timezone "$TZ_NAME" || warn "Khong dat duoc mui gio, giu nguyen: $(date +%Z)"

say "3/9 Tai khoan dich vu '$SVC_USER'"
id "$SVC_USER" >/dev/null 2>&1 || useradd --system --home-dir "$DIR" --shell /usr/sbin/nologin "$SVC_USER"

say "4/9 Chep ma nguon vao $DIR"
mkdir -p "$DIR"
for d in app scripts docs deploy tests; do
  [ -d "$SRC/$d" ] && rsync -a --delete --exclude '__pycache__' "$SRC/$d/" "$DIR/$d/"
done
install -m 644 "$SRC/requirements.txt" "$DIR/requirements.txt"
[ -f "$SRC/CLAUDE.md" ] && install -m 644 "$SRC/CLAUDE.md" "$DIR/CLAUDE.md"
if [ ! -f "$DIR/config.toml" ]; then
  install -m 640 "$SRC/config.toml" "$DIR/config.toml"
  sed -i -E "s/^port *= *[0-9]+/port = $PORT/" "$DIR/config.toml"
else
  if ! cmp -s "$SRC/config.toml" "$DIR/config.toml"; then
    install -m 640 "$SRC/config.toml" "$DIR/config.toml.new"
    warn "Giu nguyen config.toml hien co. Ban mau moi o $DIR/config.toml.new (so sanh bang: diff)"
  fi
  PORT="$(grep -E '^port *=' "$DIR/config.toml" | head -1 | sed 's/[^0-9]//g')"; PORT="${PORT:-8765}"
fi
mkdir -p "$DIR/data" "$DIR/skills" "$DIR/backups"

say "5/9 Moi truong Python va thu vien"
[ -x "$DIR/.venv/bin/python" ] || python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install --quiet --upgrade pip
"$DIR/.venv/bin/pip" install --quiet -r "$DIR/requirements.txt"

say "6/9 Ollama va mo hinh AI"
if [ "$SKIP_OLLAMA" = 1 ]; then
  warn "Bo qua Ollama (--skip-ollama): tu bao dam http://127.0.0.1:11434 co qwen2.5:7b va bge-m3"
else
  command -v nvidia-smi >/dev/null 2>&1 || warn "Khong thay nvidia-smi: cai driver NVIDIA (ubuntu-drivers install) va khoi dong lai de chay bang GPU"
  if ! command -v ollama >/dev/null 2>&1; then
    echo "Cai Ollama bang script chinh thuc tu ollama.com (can Internet)..."
    curl -fsSL https://ollama.com/install.sh | sh
  fi
  mkdir -p /etc/systemd/system/ollama.service.d
  install -m 644 "$DIR/deploy/ubuntu/ollama-override.conf" /etc/systemd/system/ollama.service.d/override.conf
  systemctl daemon-reload
  systemctl enable --now ollama
  systemctl restart ollama
  for _ in $(seq 1 30); do curl -fs --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null && break; sleep 1; done
  curl -fs --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null || die "Ollama khong tra loi o 127.0.0.1:11434 (xem: journalctl -u ollama)"
  if [ "$SKIP_MODELS" = 1 ]; then
    warn "Bo qua tai mo hinh (--skip-models). Tai sau: ollama pull qwen2.5:7b && ollama pull bge-m3"
  else
    ollama pull qwen2.5:7b
    ollama pull bge-m3
  fi
fi

say "7/9 Quyen thu muc, tai khoan quan tri, khoa sao luu"
chown -R "$SVC_USER:$SVC_USER" "$DIR"
chmod 750 "$DIR"; chmod 700 "$DIR/data" "$DIR/backups"; chmod 640 "$DIR/config.toml"
run_app() { (cd "$DIR" && runuser -u "$SVC_USER" -- "$DIR/.venv/bin/python" "$@"); }
FIRST_ADMIN_FILE=/root/magiclink-first-admin.txt
out="$(run_app -m scripts.bootstrap_customer)"; echo "$out"
if echo "$out" | grep -q "Mat khau tam\|Mật khẩu tạm"; then
  echo "$out" > "$FIRST_ADMIN_FILE"; chmod 600 "$FIRST_ADMIN_FILE"
  warn "Mat khau admin tam cung duoc luu o $FIRST_ADMIN_FILE (xoa file sau khi da ghi lai)"
fi
run_app -c "from app.services import backup; backup.key()"   # tao backup.key ngay bay gio
chmod 600 "$DIR/backup.key"

say "8/9 Dich vu tu khoi dong (systemd)"
sed -e "s#__DIR__#$DIR#g" -e "s#__USER__#$SVC_USER#g" "$DIR/deploy/ubuntu/magiclink.service" > /etc/systemd/system/magiclink.service
systemctl daemon-reload
systemctl enable magiclink
systemctl restart magiclink
for _ in $(seq 1 30); do curl -fs --max-time 2 "http://127.0.0.1:${PORT}/login" >/dev/null && break; sleep 1; done

say "9/9 Tuong lua UFW"
if [ "$SKIP_UFW" = 1 ]; then
  warn "Bo qua UFW (--skip-ufw)"
else
  ufw default deny incoming >/dev/null
  ufw default allow outgoing >/dev/null
  ufw allow OpenSSH >/dev/null   # mo cong 22 truoc de khong tu khoa minh khi dang SSH
  if [ -n "$LAN_CIDR" ]; then
    ufw allow from "$LAN_CIDR" to any port "$PORT" proto tcp >/dev/null
    echo "Da cho phep $LAN_CIDR vao cong $PORT"
  else
    warn "Chua co --lan-cidr nen KHONG mo cong $PORT: nguoi dung LAN chua vao duoc. Mo bang: ufw allow from 192.168.x.0/24 to any port $PORT proto tcp"
  fi
  ufw --force enable >/dev/null
  warn "Neu SSH khong dung cong 22, hay mo cong do truoc khi dang xuat (ufw allow <cong>/tcp)"
fi

say "Kiem tra suc khoe"
bash "$DIR/deploy/ubuntu/healthcheck.sh" "$DIR" || true

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
cat <<EOF

HOAN TAT.
  Truy cap trong LAN : http://${IP:-<IP-may-chu>}:${PORT}
  Dang nhap lan dau  : admin + mat khau tam o tren (he thong bat doi ngay)
  Xem log            : journalctl -u magiclink -f
  Khoi dong lai      : sudo systemctl restart magiclink
  Kiem tra           : bash $DIR/deploy/ubuntu/healthcheck.sh
  Khoa sao luu       : $DIR/backup.key  -> CHEP RA NOI AN TOAN (USB/kho khac), mat khoa la khong giai ma duoc ban sao luu
  Huong dan day du   : $DIR/docs/HUONG_DAN_TRIEN_KHAI.md
EOF
