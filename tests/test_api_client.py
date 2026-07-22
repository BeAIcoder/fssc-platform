"""APIClient 集成测试 - 验证直接API客户端模块的核心逻辑。

使用 AsyncMock 模拟 aiohttp 会话和响应对象，验证 APIClient 的方法
是否正确处理端点管理、候选路径生成和API查询逻辑。
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

import config
from api_client import APIClient


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def api_client():
    """创建 APIClient 实例（重试次数=0，避免测试变慢）。"""
    client = APIClient("http://portal.REDACTED_DOMAIN.com")
    client._max_retries = 0  # 默认不重试，重试行为在专门测试里验证
    return client


@pytest.fixture
def mock_session():
    """创建模拟的 aiohttp ClientSession。"""
    session = AsyncMock()
    session.closed = False
    session.close = AsyncMock()
    return session


# ---------------------------------------------------------------------------
# 测试用例 - update_endpoints
# ---------------------------------------------------------------------------


class TestAPIClientUpdateEndpoints:
    """测试 APIClient.update_endpoints() 方法。"""

    def test_update_endpoints_stores_data(self, api_client):
        """验证正确存储端点数据。"""
        endpoints = {
            "data_query": [
                {
                    "url_pattern": "/api/payment-pool/list",
                    "url_example": "http://portal.REDACTED_DOMAIN.com/api/payment-pool/list",
                    "method": "GET",
                }
            ],
            "download": [
                {
                    "url_pattern": "/api/attachment/download/{id}",
                    "url_example": "",
                    "method": "GET",
                }
            ],
        }

        api_client.update_endpoints(endpoints)

        assert api_client._discovered_endpoints == endpoints
        assert "data_query" in api_client._discovered_endpoints
        assert "download" in api_client._discovered_endpoints
        assert len(api_client._discovered_endpoints["data_query"]) == 1

    def test_update_endpoints_with_empty_dict(self, api_client):
        """验证空字典不报错。"""
        # 先设置一些数据
        api_client._discovered_endpoints = {"old": [{"url_pattern": "/old"}]}

        api_client.update_endpoints({})

        assert api_client._discovered_endpoints == {}


# ---------------------------------------------------------------------------
# 测试用例 - _get_candidate_paths
# ---------------------------------------------------------------------------


class TestAPIClientGetCandidatePaths:
    """测试 APIClient._get_candidate_paths() 方法。"""

    def test_get_candidate_paths_with_discovered(self, api_client):
        """验证发现的端点路径排在兜底路径前面。"""
        api_client._discovered_endpoints = {
            "data_query": [
                {"url_pattern": "", "url_example": "http://portal.REDACTED_DOMAIN.com/api/discovered/query"},
            ]
        }

        fallback = ["/api/payment-pool/list", "/api/finance/query"]
        result = api_client._get_candidate_paths("data_query", fallback)

        assert result[0] == "/api/discovered/query"
        assert "/api/payment-pool/list" in result
        assert "/api/finance/query" in result

    def test_get_candidate_paths_without_discovered(self, api_client):
        """验证无发现端点时返回兜底路径。"""
        api_client._discovered_endpoints = {}

        fallback = ["/api/payment-pool/list", "/api/finance/query"]
        result = api_client._get_candidate_paths("data_query", fallback)

        assert result == fallback

    def test_get_candidate_paths_extracts_path_from_url(self, api_client):
        """验证从完整URL中正确提取路径部分。"""
        api_client._discovered_endpoints = {
            "data_query": [
                {
                    "url_pattern": "",
                    "url_example": "http://portal.REDACTED_DOMAIN.com:8080/api/v2/payment/list?page=1",
                }
            ]
        }

        result = api_client._get_candidate_paths("data_query", [])

        assert result == ["/api/v2/payment/list"]

    def test_get_candidate_paths_deduplicates(self, api_client):
        """验证去重逻辑。"""
        api_client._discovered_endpoints = {
            "data_query": [
                {"url_pattern": "", "url_example": "http://portal.REDACTED_DOMAIN.com/api/payment-pool/list"},
            ]
        }

        # 兜底路径中包含与发现端点相同的路径
        fallback = ["/api/payment-pool/list", "/api/other/query"]
        result = api_client._get_candidate_paths("data_query", fallback)

        # /api/payment-pool/list 只应出现一次
        assert result.count("/api/payment-pool/list") == 1
        assert result[0] == "/api/payment-pool/list"
        assert "/api/other/query" in result

    def test_get_candidate_paths_replaces_id_placeholder(self, api_client):
        """验证 url_pattern 中的 {id} 占位符被正确替换。"""
        api_client._discovered_endpoints = {
            "data_query": [
                {"url_pattern": "http://portal.REDACTED_DOMAIN.com/api/record/{id}", "url_example": ""},
            ]
        }

        result = api_client._get_candidate_paths("data_query", [])

        assert "/api/record/{record_id}" in result


# ---------------------------------------------------------------------------
# 测试用例 - query_records
# ---------------------------------------------------------------------------


class TestAPIClientQueryRecords:
    """测试 APIClient.query_records() 方法。"""

    @pytest.mark.asyncio
    async def test_query_records_returns_data_on_success(self, api_client, mock_session):
        """验证API返回数据时正确解析记录。"""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            "data": {
                "list": [
                    {"document_no": "DOC-001", "amount": "15000"},
                    {"document_no": "DOC-002", "amount": "3200"},
                ]
            }
        })
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session.request = MagicMock(return_value=mock_response)

        with patch.object(api_client, "_ensure_session", return_value=mock_session):
            with patch.object(api_client, "_get_candidate_paths", return_value=["/api/payment-pool/list"]):
                result = await api_client.query_records("2026-01-01", "2026-06-01")

        assert len(result) == 2
        assert result[0]["document_no"] == "DOC-001"
        assert result[1]["amount"] == "3200"

    @pytest.mark.asyncio
    async def test_query_records_returns_empty_on_failure(self, api_client, mock_session):
        """验证所有候选路径失败时返回空列表。"""
        mock_response = AsyncMock()
        mock_response.status = 500
        mock_response.text = AsyncMock(return_value="Internal Server Error")
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session.request = MagicMock(return_value=mock_response)

        with patch.object(api_client, "_ensure_session", return_value=mock_session):
            with patch.object(api_client, "_get_candidate_paths", return_value=["/api/bad/path"]):
                result = await api_client.query_records("2026-01-01", "2026-06-01")

        assert result == []

    @pytest.mark.asyncio
    async def test_query_records_parses_records_key(self, api_client, mock_session):
        """验证API返回 records 键时正确解析。"""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            "records": [
                {"document_no": "DOC-100"},
            ]
        })
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session.request = MagicMock(return_value=mock_response)

        with patch.object(api_client, "_ensure_session", return_value=mock_session):
            with patch.object(api_client, "_get_candidate_paths", return_value=["/api/payment-pool/list"]):
                result = await api_client.query_records("2026-01-01", "2026-06-01")

        assert len(result) == 1
        assert result[0]["document_no"] == "DOC-100"

    @pytest.mark.asyncio
    async def test_query_records_parses_rows_key(self, api_client, mock_session):
        """验证API返回 rows 键时正确解析。"""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            "rows": [
                {"document_no": "DOC-200"},
            ]
        })
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session.request = MagicMock(return_value=mock_response)

        with patch.object(api_client, "_ensure_session", return_value=mock_session):
            with patch.object(api_client, "_get_candidate_paths", return_value=["/api/payment-pool/list"]):
                result = await api_client.query_records("2026-01-01", "2026-06-01")

        assert len(result) == 1
        assert result[0]["document_no"] == "DOC-200"


# ---------------------------------------------------------------------------
# 测试用例 - _request 重试逻辑
# ---------------------------------------------------------------------------


class TestAPIClientRetry:
    """测试 APIClient._request() 的重试退避逻辑。"""

    def _make_response(self, status, json_data=None, text_body="error"):
        """构造模拟响应。"""
        resp = AsyncMock()
        resp.status = status
        resp.json = AsyncMock(return_value=json_data or {})
        resp.text = AsyncMock(return_value=text_body)
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=False)
        return resp

    @pytest.mark.asyncio
    async def test_retry_on_5xx_then_success(self, api_client):
        """5xx 错误应触发重试，最终成功时返回数据。"""
        api_client._max_retries = 3
        api_client._retry_base_delay = 0  # 避免测试延迟

        # 第一次 500，第二次 200
        resp_500 = self._make_response(500, text_body="Internal Error")
        resp_200 = self._make_response(200, json_data={"data": {"list": [{"id": 1}]}})

        session = AsyncMock()
        session.closed = False
        session.request = MagicMock(side_effect=[resp_500, resp_200])

        with patch.object(api_client, "_ensure_session", return_value=session):
            with patch("api_client.asyncio.sleep", new_callable=AsyncMock):
                result = await api_client._request("GET", "/api/test")

        assert result is not None
        assert result["data"]["list"][0]["id"] == 1
        assert session.request.call_count == 2

    @pytest.mark.asyncio
    async def test_no_retry_on_4xx(self, api_client):
        """4xx 客户端错误不应重试。"""
        api_client._max_retries = 3

        resp_404 = self._make_response(404, text_body="Not Found")

        session = AsyncMock()
        session.closed = False
        session.request = MagicMock(return_value=resp_404)

        with patch.object(api_client, "_ensure_session", return_value=session):
            result = await api_client._request("GET", "/api/test")

        assert result is None
        assert session.request.call_count == 1  # 只调用一次，没有重试

    @pytest.mark.asyncio
    async def test_retry_on_network_error(self, api_client):
        """网络错误（ClientError）应触发重试。"""
        api_client._max_retries = 2
        api_client._retry_base_delay = 0

        session = AsyncMock()
        session.closed = False
        # 前两次抛异常，第三次成功
        resp_ok = self._make_response(200, json_data={"ok": True})
        session.request = MagicMock(
            side_effect=[aiohttp.ClientError("conn refused"), aiohttp.ClientError("timeout"), resp_ok]
        )

        with patch.object(api_client, "_ensure_session", return_value=session):
            with patch("api_client.asyncio.sleep", new_callable=AsyncMock):
                result = await api_client._request("GET", "/api/test")

        assert result is not None
        assert result["ok"] is True
        assert session.request.call_count == 3

    @pytest.mark.asyncio
    async def test_retry_exhausted_returns_none(self, api_client):
        """重试耗尽后返回 None。"""
        api_client._max_retries = 2
        api_client._retry_base_delay = 0

        resp_500 = self._make_response(500, text_body="Server Error")

        session = AsyncMock()
        session.closed = False
        session.request = MagicMock(return_value=resp_500)

        with patch.object(api_client, "_ensure_session", return_value=session):
            with patch("api_client.asyncio.sleep", new_callable=AsyncMock):
                result = await api_client._request("GET", "/api/test")

        assert result is None
        # 1 initial + 2 retries = 3 calls
        assert session.request.call_count == 3

    @pytest.mark.asyncio
    async def test_zero_retries_no_retry(self, api_client):
        """_max_retries=0 时不重试。"""
        api_client._max_retries = 0

        resp_500 = self._make_response(500, text_body="Server Error")

        session = AsyncMock()
        session.closed = False
        session.request = MagicMock(return_value=resp_500)

        with patch.object(api_client, "_ensure_session", return_value=session):
            result = await api_client._request("GET", "/api/test")

        assert result is None
        assert session.request.call_count == 1

    def test_configurable_timeout(self):
        """验证超时从 config 读取。"""
        client = APIClient("http://test.com")
        # 默认值来自 config.API_TIMEOUT_SECONDS
        assert client._timeout_seconds == config.API_TIMEOUT_SECONDS

    @pytest.mark.asyncio
    async def test_batch_download_uses_concurrency(self, api_client, tmp_path):
        """验证批量下载使用并发（gather 而非串行 for 循环）。"""
        api_client._batch_concurrency = 3
        record_ids = ["r1", "r2", "r3"]

        # mock download_attachment 返回全 True
        with patch.object(
            api_client,
            "download_attachment",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_dl:
            results = await api_client.batch_download_attachments(
                record_ids, str(tmp_path)
            )

        assert len(results) == 3
        assert all(results.values())
        assert mock_dl.call_count == 3

    @pytest.mark.asyncio
    async def test_batch_download_respects_concurrency_limit(self, api_client, tmp_path):
        """验证并发数被 Semaphore 限制。"""
        api_client._batch_concurrency = 2
        record_ids = [f"r{i}" for i in range(6)]

        concurrent = 0
        max_concurrent = 0

        async def _track_download(rid, path):
            nonlocal concurrent, max_concurrent
            concurrent += 1
            max_concurrent = max(max_concurrent, concurrent)
            await asyncio.sleep(0.01)  # 模拟IO
            concurrent -= 1
            return True

        with patch.object(api_client, "download_attachment", side_effect=_track_download):
            await api_client.batch_download_attachments(record_ids, str(tmp_path))

        # 并发数不应超过 _batch_concurrency
        assert max_concurrent <= 2
