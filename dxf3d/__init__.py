"""DXF 도면 → 3D 솔리드 변환."""
from .build import ConvertError, convert

__all__ = ["convert", "ConvertError"]
