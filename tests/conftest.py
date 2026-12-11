import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="magiclink_test_")
os.environ["MAGICLINK_DATA"] = _tmp
# các thư mục/khóa của tính năng mới cũng nằm trong thư mục tạm, không đụng vào dữ liệu thật
os.environ["MAGICLINK_SKILLS"] = str(Path(_tmp) / "skills")
os.environ["MAGICLINK_BACKUPS"] = str(Path(_tmp) / "backups")
os.environ["MAGICLINK_BACKUP_KEY"] = str(Path(_tmp) / "backup.key")
os.environ["MAGICLINK_NO_SCHEDULER"] = "1"
