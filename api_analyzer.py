"""前端源码分析与API发现模块

拦截浏览器网络请求，自动发现和分类财务共享平台的API端点，
评估直接调用API进行批量处理的可行性。
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from logger import logger, log_operation, log_error


@dataclass
class CapturedRequest:
    """捕获的网络请求数据结构"""
    url: str
    method: str
    headers: dict
    params: dict
    response_status: int
    response_body_preview: str  # 前500字符
    timestamp: str
    request_type: str  # 'xhr' 或 'fetch'


# API分类关键词映射
_CATEGORY_KEYWORDS = {
    "data_query": ["list", "query", "search", "page", "find", "get"],
    "download": ["download", "attachment", "file", "attach", "preview"],
    "auth": ["login", "auth", "token", "session", "sso", "captcha"],
    "export": ["export", "excel", "pdf", "csv", "report"],
}

_BODY_PREVIEW_MAX_LENGTH = 500


class APIAnalyzer:
    """前端源码分析与API发现

    通过浏览器网络请求拦截，自动发现和分类平台的API端点，
    评估直接调用API进行批量处理的可行性。
    """

    def __init__(self, browser_manager):
        """初始化API分析器

        Args:
            browser_manager: 浏览器管理器实例，需提供 page 属性
        """
        self.browser_manager = browser_manager
        self._captured_requests: list[CapturedRequest] = []
        self._is_capturing = False
        self._categorized: dict[str, list[dict]] = {
            "data_query": [],
            "download": [],
            "auth": [],
            "export": [],
            "other": [],
        }
        logger.info("APIAnalyzer 初始化完成")

    async def start_capture(self) -> None:
        """启用网络请求拦截

        拦截页面所有 XHR 和 fetch 请求，记录请求与响应信息。
        """
        if self._is_capturing:
            logger.warning("网络请求捕获已在运行中")
            return

        page = await self.browser_manager.get_page()

        async def _on_request(request):
            if not self._is_capturing:
                return
            resource_type = request.resource_type
            if resource_type not in ("xhr", "fetch"):
                return

            parsed = urlparse(request.url)
            params = parse_qs(parsed.query)
            # 将列表值转为单值
            flat_params = {k: v[0] if len(v) == 1 else v for k, v in params.items()}

            captured = CapturedRequest(
                url=request.url,
                method=request.method,
                headers=dict(request.headers),
                params=flat_params,
                response_status=0,
                response_body_preview="",
                timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                request_type=resource_type,
            )
            self._captured_requests.append(captured)

        async def _on_response(response):
            if not self._is_capturing:
                return
            if response.request.resource_type not in ("xhr", "fetch"):
                return

            # 匹配到已捕获的请求（取最后一条同URL同method的）
            for req in reversed(self._captured_requests):
                if req.url == response.url and req.method == response.request.method and req.response_status == 0:
                    req.response_status = response.status
                    try:
                        body = await response.text()
                        req.response_body_preview = body[:_BODY_PREVIEW_MAX_LENGTH]
                    except Exception as e:
                        req.response_body_preview = f"<无法读取响应体: {e}>"
                    break

        page.on("request", _on_request)
        page.on("response", _on_response)

        self._is_capturing = True
        self._captured_requests.clear()
        log_operation("启动网络请求捕获", "拦截XHR和Fetch请求")

    async def stop_capture(self) -> list[CapturedRequest]:
        """停止拦截并返回捕获的请求列表

        Returns:
            捕获的请求列表
        """
        self._is_capturing = False
        log_operation("停止网络请求捕获", f"共捕获 {len(self._captured_requests)} 个请求")
        return list(self._captured_requests)

    def _classify_url(self, url: str) -> str:
        """根据URL关键词对API进行分类

        Args:
            url: 请求URL

        Returns:
            分类名称
        """
        url_lower = url.lower()
        for category, keywords in _CATEGORY_KEYWORDS.items():
            for keyword in keywords:
                if keyword in url_lower:
                    return category
        return "other"

    def _extract_url_pattern(self, url: str) -> str:
        """提取URL模式（将路径中的数字ID替换为占位符）

        Args:
            url: 原始URL

        Returns:
            模式化URL
        """
        parsed = urlparse(url)
        path_parts = parsed.path.split("/")
        pattern_parts = []
        for part in path_parts:
            if part.isdigit() or (len(part) >= 32 and all(c in "0123456789abcdef" for c in part.lower())):
                pattern_parts.append("{id}")
            elif len(part) == 32 and "-" in part:
                # UUID格式
                pattern_parts.append("{uuid}")
            else:
                pattern_parts.append(part)
        return f"{parsed.scheme}://{parsed.netloc}{'/'.join(pattern_parts)}"

    async def analyze_endpoints(self) -> dict[str, list[dict]]:
        """分析捕获的请求，识别和分类API端点

        对每个唯一端点提取：
        - URL模式
        - HTTP方法
        - 必需参数
        - 认证头
        - 响应格式

        Returns:
            按类别分类的端点字典
        """
        if not self._captured_requests:
            logger.warning("没有捕获到任何请求，请先执行 start_capture()")
            return self._categorized

        # 按URL模式+方法去重，合并信息
        endpoint_map: dict[str, dict] = {}

        for req in self._captured_requests:
            pattern = self._extract_url_pattern(req.url)
            key = f"{req.method}:{pattern}"

            if key not in endpoint_map:
                category = self._classify_url(req.url)
                # 识别认证相关头
                auth_headers = {}
                for hname, hval in req.headers.items():
                    hname_lower = hname.lower()
                    if hname_lower in ("authorization", "token", "x-token", "x-access-token",
                                       "cookie", "x-csrf-token", "x-xsrf-token",
                                       "x-requested-with"):
                        auth_headers[hname] = hval if len(hval) < 80 else hval[:77] + "..."

                # 推断响应格式
                response_format = "unknown"
                if req.response_body_preview:
                    body_stripped = req.response_body_preview.strip()
                    if body_stripped.startswith("{") or body_stripped.startswith("["):
                        response_format = "json"
                    elif body_stripped.startswith("<?xml") or body_stripped.startswith("<"):
                        response_format = "xml"
                    elif body_stripped.startswith("PK"):
                        response_format = "binary(zip)"
                    elif "%PDF" in body_stripped[:10]:
                        response_format = "pdf"

                endpoint_map[key] = {
                    "url_pattern": pattern,
                    "url_example": req.url,
                    "method": req.method,
                    "category": category,
                    "observed_params": dict(req.params) if req.params else {},
                    "auth_headers": auth_headers,
                    "response_status": req.response_status,
                    "response_format": response_format,
                    "response_preview": req.response_body_preview[:200] if req.response_body_preview else "",
                    "request_type": req.request_type,
                    "hit_count": 1,
                }
            else:
                # 合并观测到的参数
                existing = endpoint_map[key]
                if req.params:
                    for pname, pval in req.params.items():
                        if pname not in existing["observed_params"]:
                            existing["observed_params"][pname] = pval
                existing["hit_count"] += 1

        # 按类别归类
        for ep in endpoint_map.values():
            cat = ep.pop("category")
            self._categorized[cat].append(ep)

        log_operation("分析API端点", " | ".join(
            f"{cat}: {len(eps)}个" for cat, eps in self._categorized.items()
        ))
        return dict(self._categorized)

    async def test_api_access(self, endpoint: dict) -> bool:
        """测试API是否可以直接调用

        使用捕获的认证令牌尝试直接请求，验证API可访问性。

        Args:
            endpoint: 端点信息字典，需包含 url_example, method, auth_headers 等

        Returns:
            API是否可直接访问
        """
        try:
            page = await self.browser_manager.get_page()
            url = endpoint.get("url_example", "")
            method = endpoint.get("method", "GET")
            auth_headers = endpoint.get("auth_headers", {})

            if not url:
                logger.warning("端点缺少URL，跳过测试")
                return False

            # 通过浏览器上下文发起请求，自动携带cookie
            # 构建fetch选项
            fetch_options = {"method": method}
            if auth_headers:
                fetch_options["headers"] = auth_headers

            # 使用page.evaluate在浏览器上下文中执行fetch
            js_code = """
            async (args) => {
                const [url, options] = args;
                try {
                    const resp = await fetch(url, options);
                    const status = resp.status;
                    const body = await resp.text();
                    return { ok: resp.ok, status: status, bodyLength: body.length, bodyPreview: body.substring(0, 200) };
                } catch (e) {
                    return { ok: false, status: 0, error: e.message };
                }
            }
            """
            result = await page.evaluate(js_code, [url, fetch_options])

            is_accessible = result.get("ok", False)
            status = result.get("status", 0)

            log_operation(
                "测试API访问",
                f"URL: {url[:80]}... | 方法: {method} | 状态: {status} | 可访问: {is_accessible}"
            )
            return bool(is_accessible)

        except Exception as e:
            log_error("测试API访问", e)
            return False

    def generate_report(self) -> str:
        """生成API发现报告（Markdown格式）

        包含端点详情、可行性评估和建议方案。

        Returns:
            Markdown格式的报告字符串
        """
        lines: list[str] = []
        lines.append("# 财务共享平台 API 发现报告")
        lines.append("")
        lines.append(f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"捕获请求总数: {len(self._captured_requests)}")
        lines.append("")

        # 分类摘要
        lines.append("## 端点分类摘要")
        lines.append("")
        lines.append("| 类别 | 数量 | 说明 |")
        lines.append("|------|------|------|")
        category_desc = {
            "data_query": "数据查询接口（列表/搜索/分页）",
            "download": "附件下载接口",
            "auth": "认证/令牌接口",
            "export": "导出接口（Excel/PDF等）",
            "other": "其他接口",
        }
        for cat, eps in self._categorized.items():
            lines.append(f"| {cat} | {len(eps)} | {category_desc.get(cat, '')} |")
        lines.append("")

        # 各类别详情
        for cat, eps in self._categorized.items():
            if not eps:
                continue
            cat_name = {
                "data_query": "数据查询接口",
                "download": "附件下载接口",
                "auth": "认证/令牌接口",
                "export": "导出接口",
                "other": "其他接口",
            }.get(cat, cat)
            lines.append(f"## {cat_name}")
            lines.append("")

            for i, ep in enumerate(eps, 1):
                lines.append(f"### {i}. `{ep['method']} {ep['url_pattern']}`")
                lines.append("")
                lines.append(f"- **请求方法**: {ep['method']}")
                lines.append(f"- **URL示例**: `{ep.get('url_example', 'N/A')}`")
                lines.append(f"- **观测参数**: {_fmt_dict(ep.get('observed_params', {}))}")
                lines.append(f"- **认证头**: {_fmt_dict(ep.get('auth_headers', {}))}")
                lines.append(f"- **响应状态**: {ep.get('response_status', 'N/A')}")
                lines.append(f"- **响应格式**: {ep.get('response_format', 'unknown')}")
                lines.append(f"- **调用次数**: {ep.get('hit_count', 1)}")
                if ep.get("response_preview"):
                    preview = ep["response_preview"].replace("`", "'").replace("\n", " ")
                    lines.append(f"- **响应预览**: `{preview[:150]}`")
                lines.append("")

        # 可行性评估
        lines.append("## 可行性评估")
        lines.append("")

        has_auth = bool(self._categorized.get("auth"))
        has_query = bool(self._categorized.get("data_query"))
        has_download = bool(self._categorized.get("download"))
        has_export = bool(self._categorized.get("export"))

        if has_query or has_download:
            lines.append("### API直接调用可行性")
            lines.append("")
            if has_auth:
                lines.append("- ✅ 已识别认证接口，可获取访问令牌")
            else:
                lines.append("- ⚠️ 未识别独立认证接口，可能依赖浏览器Cookie/Session")
            if has_query:
                lines.append("- ✅ 已识别数据查询接口，可通过API批量查询记录")
            else:
                lines.append("- ❌ 未识别数据查询接口，需依赖浏览器自动化筛选")
            if has_download:
                lines.append("- ✅ 已识别附件下载接口，可通过API批量下载附件")
            else:
                lines.append("- ❌ 未识别附件下载接口，需依赖浏览器自动化下载")
            if has_export:
                lines.append("- ✅ 已识别导出接口，可直接导出台账")
            else:
                lines.append("- ⚠️ 未识别导出接口，需通过浏览器自动化导出")
            lines.append("")

        lines.append("## 建议方案")
        lines.append("")
        if has_query and has_download and has_auth:
            lines.append("1. **推荐混合方案**: 优先使用API进行数据查询和附件批量下载，浏览器自动化处理登录和导出")
            lines.append("2. 使用认证接口获取令牌，直接调用数据查询API获取记录列表")
            lines.append("3. 批量调用附件下载API下载所有附件，避免逐条浏览器操作")
            lines.append("4. 浏览器自动化仅用于无法通过API完成的操作（如打印PDF）")
        elif has_query or has_download:
            lines.append("1. **部分API方案**: 对已识别的API端点使用直接调用，其余操作通过浏览器自动化完成")
            lines.append("2. 需通过浏览器Cookie传递认证信息")
            lines.append("3. 未识别API的操作仍需浏览器自动化处理")
        else:
            lines.append("1. **浏览器自动化方案**: 未发现可用的批量处理API，建议全部通过浏览器自动化实现")
            lines.append("2. 后续可手动分析平台前端代码，寻找隐藏的API端点")
            lines.append("3. 关注页面中的导出按钮、批量操作功能，可能触发未拦截的API请求")
        lines.append("")

        return "\n".join(lines)

    def save_report(self, filepath: str) -> None:
        """将报告保存到文件

        Args:
            filepath: 报告保存路径
        """
        try:
            report = self.generate_report()
            path = Path(filepath)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(report, encoding="utf-8")
            log_operation("保存API报告", f"路径: {filepath}")
        except Exception as e:
            log_error("保存API报告", e)
            raise


def _fmt_dict(d: dict) -> str:
    """格式化字典为可读字符串"""
    if not d:
        return "无"
    items = [f"{k}={v}" for k, v in d.items()]
    return ", ".join(items)
