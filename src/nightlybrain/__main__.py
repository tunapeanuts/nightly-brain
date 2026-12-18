"""`python -m nightlybrain` で CLI を起動する（定期実行の入口が使う）。"""

from .cli import app

app(prog_name="nightlybrain")
