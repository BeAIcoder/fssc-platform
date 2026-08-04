"""直接API客户端模块

当API分析器发现可用的API端点时，作为浏览器自动化的补充/替代方案，
通过直接调用API实现批量数据处理，提升执行效率。

注意：浏览器自动化是主要方法，此模块为后备/优化方案。
所有方法均优雅处理API不可用的情况。
"""

import asyncio

from pathlib import Path
from typing import Optional

import aiohttp

import config
from logger import logger, log_operation, log_error


class APIClient:
    """财务共享平台直接API客户端

    通过已发现的API端点直接与平台交互，
    作为浏览器自动化的高性能补充方案。
    """

    def __init__(self, base_url: str):
        """初始化API客户端

        Args:
            base_url: 平台基础URL，如 http://portal.example.com
        """
        self.base_url = base_url.rstrip("/")
        self._token: Optional[str] = None
        self._cookies: dict = {}
        self._session: Optional[aiohttp.ClientSession] = None
        self._headers: dict = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "XMLHttpRequest",
        }
        # APIAnalyzer 发现的端点缓存
        self._discovered_endpoints: dict[str, list[dict]] = {}
        # 从 config 读取超时和重试参数
        self._timeout_seconds = getattr(config, "API_TIMEOUT_SECONDS", 30)
        self._max_retries = getattr(config, "API_MAX_RETRIES", 3)
        self._retry_base_delay = getattr(config, "API_RETRY_BASE_DELAY", 1.0)
        self._batch_concurrency = getattr(config, "API_BATCH_CONCURRENCY", 5)
        logger.info(f"APIClient 初始化，基础URL: {self.base_url} | 超时: {self._timeout_seconds}s | 重试: {self._max_retries}")

    def set_auth(self, token: str, cookies: dict) -> None:
        """设置认证信息

        Args:
            token: 认证令牌（Bearer token 或自定义token）
            cookies: 认证Cookie字典
        """
        self._token = token
        self._cookies = cookies
        if token:
            self._headers["Authorization"] = f"Bearer {token}"
        log_operation("设置API认证信息", f"Token: {'***' + token[-8:] if token and len(token) > 8 else '已设置'}")

    def update_endpoints(self, categorized_endpoints: dict[str, list[dict]]) -> None:
        """从 APIAnalyzer 的发现结果更新端点缓存。

        将发现的端点按类别存储，作为后续 API 调用的优先候选路径。

        Args:
            categorized_endpoints: APIAnalyzer.analyze_endpoints() 返回的分类端点字典。
        """
        self._discovered_endpoints = categorized_endpoints
        total = sum(len(eps) for eps in categorized_endpoints.values())
        log_operation("更新API端点缓存", f"共 {total} 个端点, 分类: {list(categorized_endpoints.keys())}")

    def _get_candidate_paths(self, category: str, fallback_paths: list[str]) -> list[str]:
        """获取候选API路径，优先使用发现的端点。

        Args:
            category: 端点分类名称（如 'data_query', 'download'）。
            fallback_paths: 兜底的猜测路径列表。

        Returns:
            合并后的候选路径列表（发现的端点在前）。
        """
        paths: list[str] = []

        # 优先使用发现的端点
        discovered = self._discovered_endpoints.get(category, [])
        for ep in discovered:
            url_pattern = ep.get("url_pattern", "")
            url_example = ep.get("url_example", "")
            # 从完整URL中提取路径部分
            if url_example:
                from urllib.parse import urlparse
                parsed = urlparse(url_example)
                if parsed.path and parsed.path not in paths:
                    paths.append(parsed.path)
            elif url_pattern:
                from urllib.parse import urlparse
                parsed = urlparse(url_pattern)
                path = parsed.path
                # 将 {id} 占位符替换为通用格式
                path = path.replace("{id}", "{record_id}" if category == "data_query" else "{attachment_id}")
                if path and path not in paths:
                    paths.append(path)

        # 补充兜底路径
        for path in fallback_paths:
            if path not in paths:
                paths.append(path)

        return paths

    async def _ensure_session(self) -> aiohttp.ClientSession:
        """确保aiohttp会话已创建

        Returns:
            可用的aiohttp会话
        """
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                base_url=self.base_url,
                headers=self._headers,
                cookies=self._cookies,
                timeout=aiohttp.ClientTimeout(total=self._timeout_seconds),
            )
        return self._session

    async def close(self) -> None:
        """关闭API客户端，释放资源"""
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None
            log_operation("关闭API客户端会话")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        json: Optional[dict] = None,
        **kwargs,
    ) -> Optional[dict]:
        """发送API请求的通用方法（带重试退避）

        失败时按指数退避重试（基础延迟 × 2^attempt），最多 _max_retries 次。
        4xx（客户端错误）不重试，5xx 和网络错误重试。

        Args:
            method: HTTP方法
            path: API路径
            params: 查询参数
            json: JSON请求体
            **kwargs: 其他aiohttp请求参数

        Returns:
            响应JSON数据，失败时返回None
        """
        last_error: Optional[str] = None
        for attempt in range(self._max_retries + 1):
            try:
                session = await self._ensure_session()
                async with session.request(method, path, params=params, json=json, **kwargs) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        log_operation(
                            "API请求成功",
                            f"{method} {path} | 状态: {resp.status}"
                            + (f" | 重试: {attempt}" if attempt > 0 else ""),
                        )
                        return data
                    elif 400 <= resp.status < 500:
                        # 4xx 客户端错误，不重试
                        text = await resp.text()
                        log_error(
                            "API请求失败(4xx,不重试)",
                            f"{method} {path} | 状态: {resp.status} | 响应: {text[:200]}",
                        )
                        return None
                    else:
                        # 5xx 服务端错误，可重试
                        text = await resp.text()
                        last_error = f"HTTP {resp.status}: {text[:200]}"
                        if attempt < self._max_retries:
                            delay = self._retry_base_delay * (2 ** attempt)
                            logger.warning(
                                f"API请求返回 {resp.status}，{delay:.1f}s 后重试 "
                                f"({attempt + 1}/{self._max_retries}): {method} {path}"
                            )
                            await asyncio.sleep(delay)
                            continue
                        else:
                            log_error(
                                "API请求失败(重试耗尽)",
                                f"{method} {path} | 状态: {resp.status} | 响应: {text[:200]}",
                            )
                            return None
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last_error = str(e)
                if attempt < self._max_retries:
                    delay = self._retry_base_delay * (2 ** attempt)
                    logger.warning(
                        f"API连接异常，{delay:.1f}s 后重试 "
                        f"({attempt + 1}/{self._max_retries}): {method} {path} | 错误: {e}"
                    )
                    await asyncio.sleep(delay)
                else:
                    log_error("API连接异常(重试耗尽)", e)
                    return None
            except Exception as e:
                log_error("API请求未知异常", e)
                return None

        if last_error:
            log_error("API请求失败(全部重试失败)", last_error)
        return None

    async def query_records(
        self,
        date_start: str,
        date_end: str,
        business_sources: Optional[list[str]] = None,
    ) -> list[dict]:
        """通过API查询付款池会计记录

        Args:
            date_start: 起始日期，格式 YYYY-MM-DD
            date_end: 结束日期，格式 YYYY-MM-DD
            business_sources: 业务来源列表，如 ["差旅报销单", "业务招待报销单"]

        Returns:
            查询到的记录列表，失败时返回空列表
        """
        if business_sources is None:
            business_sources = config.BUSINESS_SOURCES

        log_operation(
            "API查询记录",
            f"日期: {date_start} ~ {date_end} | 业务来源: {business_sources}",
        )

        # 尝试常见的查询端点路径（优先使用APIAnalyzer发现的端点）
        candidate_paths = self._get_candidate_paths("data_query", [
            "/api/payment-pool/list",
            "/api/finance/payment-pool/query",
            "/api/payable/list",
            "/api/v1/payment-pool",
        ])

        for path in candidate_paths:
            params = {
                "startDate": date_start,
                "endDate": date_end,
                "businessSource": ",".join(business_sources),
                "pageNo": "1",
                "pageSize": "1000",
            }
            result = await self._request("GET", path, params=params)
            if result is not None:
                # 尝试从不同响应格式中提取记录列表
                records = (
                    result.get("data", {}).get("list", [])
                    or result.get("data", {}).get("records", [])
                    or result.get("data", {}).get("rows", [])
                    or result.get("list", [])
                    or result.get("records", [])
                    or result.get("rows", [])
                )
                if isinstance(records, list):
                    log_operation("API查询记录成功", f"获取 {len(records)} 条记录")
                    return records

        logger.warning("所有候选查询端点均不可用，API查询失败")
        return []

    async def download_attachment(
        self,
        attachment_id: str,
        save_path: str,
    ) -> bool:
        """下载单个附件

        Args:
            attachment_id: 附件ID
            save_path: 保存路径

        Returns:
            是否下载成功
        """
        log_operation("API下载附件", f"附件ID: {attachment_id}")

        candidate_paths = self._get_candidate_paths("download", [
            f"/api/attachment/download/{attachment_id}",
            f"/api/file/download/{attachment_id}",
            f"/api/v1/attachment/{attachment_id}",
        ])

        try:
            session = await self._ensure_session()
            for path in candidate_paths:
                try:
                    async with session.get(path) as resp:
                        if resp.status == 200:
                            content_type = resp.headers.get("Content-Type", "")
                            # 确保是文件响应而非JSON错误
                            if "application/json" in content_type:
                                body = await resp.json()
                                if body.get("code") and body.get("code") != 200:
                                    continue

                            content = await resp.read()
                            if content:
                                save_file = Path(save_path)
                                save_file.parent.mkdir(parents=True, exist_ok=True)
                                save_file.write_bytes(content)
                                log_operation(
                                    "API下载附件成功",
                                    f"附件ID: {attachment_id} | 大小: {len(content)}字节",
                                )
                                return True
                except aiohttp.ClientError:
                    continue

            logger.warning(f"附件 {attachment_id} 所有候选下载端点均不可用")
            return False

        except Exception as e:
            log_error("API下载附件异常", e)
            return False

    async def batch_download_attachments(
        self,
        record_ids: list[str],
        save_dir: str,
    ) -> dict[str, bool]:
        """批量下载附件（带并发控制）

        使用 asyncio.Semaphore 限制并发数（由 config.API_BATCH_CONCURRENCY 控制），
        避免同时发起过多请求导致服务器拒绝或本地资源耗尽。

        Args:
            record_ids: 记录ID列表
            save_dir: 保存目录

        Returns:
            每个记录ID对应的下载结果字典 {record_id: success}
        """
        save_path = Path(save_dir)
        save_path.mkdir(parents=True, exist_ok=True)

        results: dict[str, bool] = {}
        semaphore = asyncio.Semaphore(self._batch_concurrency)

        async def _download_one(rid: str) -> None:
            async with semaphore:
                file_path = str(save_path / f"{rid}.pdf")
                results[rid] = await self.download_attachment(rid, file_path)

        log_operation(
            "API批量下载附件",
            f"共 {len(record_ids)} 条记录 | 并发: {self._batch_concurrency}",
        )

        await asyncio.gather(*[_download_one(rid) for rid in record_ids])

        success_count = sum(1 for ok in results.values() if ok)
        log_operation(
            "API批量下载附件完成",
            f"成功: {success_count}/{len(record_ids)}",
        )
        return results

    async def get_approval_process(self, record_id: str) -> dict:
        """获取审批流程数据

        Args:
            record_id: 记录/单据ID

        Returns:
            审批流程数据字典，失败时返回空字典
        """
        log_operation("API获取审批流程", f"记录ID: {record_id}")

        candidate_paths = self._get_candidate_paths("other", [
            f"/api/approval/process/{record_id}",
            f"/api/workflow/process/{record_id}",
            f"/api/v1/approval/{record_id}",
        ])

        for path in candidate_paths:
            result = await self._request("GET", path)
            if result is not None:
                data = result.get("data", result)
                if isinstance(data, dict) and data:
                    log_operation("API获取审批流程成功", f"记录ID: {record_id}")
                    return data

        logger.warning(f"记录 {record_id} 所有候选审批流程端点均不可用")
        return {}

    async def __aenter__(self):
        """异步上下文管理器入口"""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """异步上下文管理器出口"""
        await self.close()
