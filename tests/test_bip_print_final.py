# bip_print_final 单元测试 — 聚焦 _preprocess_captcha 纯函数

import io
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


class TestPreprocessCaptcha:
    """测试 BIPPrinter._preprocess_captcha"""

    def _make_test_png(self) -> bytes:
        """生成一个简单的测试PNG图片"""
        from PIL import Image
        img = Image.new("RGB", (100, 40), color=(255, 255, 255))
        # 画一些文本模拟验证码
        from PIL import ImageDraw
        draw = ImageDraw.Draw(img)
        draw.text((10, 10), "ABCD", fill=(0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def test_returns_list_of_bytes(self):
        """应返回 bytes 列表"""
        from bip_print_final import BIPPrinter
        img_bytes = self._make_test_png()
        results = BIPPrinter._preprocess_captcha(img_bytes)
        assert isinstance(results, list)
        assert len(results) == 3  # 3 种预处理策略

    def test_each_result_is_png(self):
        """每个结果应该是有效的PNG"""
        from PIL import Image
        from bip_print_final import BIPPrinter
        img_bytes = self._make_test_png()
        results = BIPPrinter._preprocess_captcha(img_bytes)
        for r in results:
            assert isinstance(r, bytes)
            assert len(r) > 0
            # 验证是有效PNG
            img = Image.open(io.BytesIO(r))
            assert img is not None

    def test_empty_input_raises(self):
        """空输入应抛出异常"""
        from bip_print_final import BIPPrinter
        with pytest.raises(Exception):
            BIPPrinter._preprocess_captcha(b"")

    def test_strategies_produce_different_output(self):
        """不同策略应产生不同输出"""
        from bip_print_final import BIPPrinter
        img_bytes = self._make_test_png()
        results = BIPPrinter._preprocess_captcha(img_bytes)
        # 至少有两个不同
        assert results[0] != results[1] or results[1] != results[2]
