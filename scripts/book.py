"""安装后可从任意工作目录运行。账本与原件路径相对调用目录解析。"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ledger.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
