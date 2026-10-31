"""跨进程契约：JSON Schema 与生成的类型。"""

from pathlib import Path

SCHEMA_DIR = Path(__file__).parent / "schemas"

__all__ = ["SCHEMA_DIR"]
