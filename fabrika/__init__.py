# -*- coding: utf-8 -*-
"""Фабрика цен — тестовая версия (бета) для Mac."""
__version__ = "0.5.1-neutral"

# 0.3.3: обход падения OpenCV 5.0 на Apple Silicon (KleidiCV, SIGSEGV в resize INTER_LINEAR
# при небольшом уменьшении, напр. 1356x737 -> 1344x736). Подтверждено отчётами macOS 02.11 03:39–03:48.
# INTER_LINEAR заменяется на INTER_LINEAR_EXACT (та же билинейная интерполяция, другой код, не падает).
try:
    import cv2 as _cv2
    if not getattr(_cv2.resize, "_fabrika_safe", False):
        _orig_resize = _cv2.resize
        def _safe_resize(src, dsize, *args, **kw):
            args = list(args)
            if len(args) >= 3:
                if args[2] == _cv2.INTER_LINEAR: args[2] = _cv2.INTER_LINEAR_EXACT
            elif kw.get("interpolation", _cv2.INTER_LINEAR) == _cv2.INTER_LINEAR:
                kw["interpolation"] = _cv2.INTER_LINEAR_EXACT
            return _orig_resize(src, dsize, *args, **kw)
        _safe_resize._fabrika_safe = True
        _cv2.resize = _safe_resize
except Exception:
    pass
