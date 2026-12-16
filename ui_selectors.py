"""集中选择器配置模块 - 将散落在各模块中的 CSS 选择器硬编码统一抽取。

所有选择器按业务功能域组织为嵌套字典，每个域内按操作分组。
选择器以列表形式存储，支持多策略回退。
参数化选择器使用 Python format 占位符 {param}，使用时通过 .format() 生成实际选择器。

维护注意：如果 FSSC 平台 UI 升级导致选择器失效，请在此文件中更新对应选择器。
每个选择器列表按优先级排列（最稳定的在前）。

用法示例:
    from ui_selectors import SELECTORS

    # 直接使用选择器列表
    for selector in SELECTORS["AUTH"]["login_button"]:
        if await safe_click(page, selector):
            break

    # 参数化选择器
    btn = SELECTORS["TABLE"]["page_button"].format(page_num=5)
    await page.click(btn)
    for selector in SELECTORS["PRINT"]["work_order_cell"]:
        s = selector.format(document_no="AP2024001")
        ...
"""

from typing import Dict, List

SELECTORS: Dict[str, Dict[str, List[str]]] = {
    # ---- 认证域：登录/登出/验证码/登录状态检测 ----
    "AUTH": {
        # 已登录状态的页面标识元素
        "logged_in_indicators": [
            "nav",
            "[class*='menu']",
            "[class*='sidebar']",
            "[class*='header']",
            "[class*='dashboard']",
            "[class*='user-info']",
            "[class*='avatar']",
            ".el-menu",
            ".ant-menu",
            ".el-dropdown",
        ],
        # FSSC 财务共享平台 - 用户名输入框
        "fssc_username": ["#username"],
        # FSSC 财务共享平台 - 密码输入框
        "fssc_password": ["#password1"],
        # FSSC 财务共享平台 - 登录按钮
        "fssc_login_button": ["#login"],
        # 通用登录表单 - 用户名输入框（多策略回退）
        "login_form_username": [
            'input[type="text"]',
            'input[name="username"]',
            'input[placeholder*="用户名"]',
            'input[placeholder*="账号"]',
            "#username",
            '.el-input input[type="text"]',
        ],
        # 填写用户名输入框
        "fill_username": [
            'input[name="username"]',
            'input[placeholder*="用户名"]',
            'input[placeholder*="账号"]',
            "#username",
            'input[type="text"]',
        ],
        # 填写密码输入框
        "fill_password": [
            'input[name="password"]',
            'input[placeholder*="密码"]',
            "#password",
            'input[type="password"]',
        ],
        # 用户名登录方式标签
        "username_tab": [
            "#lbApp",
            "text=用户名",
            'span:has-text("用户名")',
            'a:has-text("用户名")',
            'div:has-text("用户名")',
            '[class*="tab"]:has-text("用户名")',
        ],
        # 验证码输入框（根据2026-12-10页面分析更新）
        "captcha_input": [
            'input[placeholder*="验证码"]',  # 主要选择器
            'input[name="captcha"]',       # 备用选择器
            "#captcha",                   # ID选择器
            'input[name="verifyCode"]',
            'input[name="code"]',
        ],
        # 验证码图片（根据2026-12-10页面分析更新）
        "captcha_image": [
            "img#img",                    # 主要选择器（实际ID）
            "img[onclick]",               # 点击刷新选择器
            'img[alt*="验证码"]',          # alt属性选择器
            'img[src*="captcha"]',        # src属性选择器
            'img[src*="verify"]',
            '[class*="captcha"] img',
        ],
        # 验证码刷新按钮（根据2026-12-10页面分析更新）
        "captcha_refresh": [
            "img#img",                    # 点击图片本身刷新
            "img[onclick*='captcha']",    # onclick包含captcha的图片
        ],
        # 登录按钮
        "login_button": [
            "#dologin",
            ".u-loginbtn",
            'a:has-text("登录")',
            'a:has-text("登 录")',
            'button:has-text("登录")',
            'button:has-text("登 录")',
            'button:has-text("Login")',
            'input[type="submit"]',
            'button[type="submit"]',
            ".el-button--primary",
            ".ant-btn-primary",
        ],
        # 登录错误提示
        "login_error": [
            "#msg",
            ".errors",
            ".error-message",
            ".login-error",
            '[class*="error"]',
        ],
        # 登录成功标识
        # 注意：不要包含 .header / #header / [class*='home'] 等页头选择器——
        # SSO 登录页自身也有可见页头，会把"仍在登录页"误判为登录成功。
        # 登录结果的首要判据是 URL 是否离开登录页，这里仅作辅助。
        "success_indicator": [
            "nav",
            "[class*='menu']",
            "[class*='sidebar']",
            "[class*='dashboard']",
            "[class*='user-info']",
            "[class*='avatar']",
            ".el-menu",
            ".ant-menu",
            ".el-dropdown",
        ],
    },

    # ---- 导航域：菜单导航与页面跳转 ----
    "NAVIGATION": {
        # 页面内嵌 Iframe
        "iframe": ["iframe"],
        # 资金管理菜单
        "fund_management": [
            "text=资金管理",
            'span:has-text("资金管理")',
            'a:has-text("资金管理")',
            'div:has-text("资金管理")',
            '[title="资金管理"]',
            '.el-submenu__title:has-text("资金管理")',
            '.ant-menu-submenu-title:has-text("资金管理")',
        ],
        # 付款池会计菜单
        "pending_payment_pool": [
            "text=付款池会计",
            'span:has-text("付款池会计")',
            'a:has-text("付款池会计")',
            'div:has-text("付款池会计")',
            '[title="付款池会计"]',
            '.el-menu-item:has-text("付款池会计")',
            '.ant-menu-item:has-text("付款池会计")',
        ],
    },

    # ---- 筛选域：付款池会计页面的筛选条件 ----
    "FILTER": {
        # 起始日期输入框
        "date_from": [
            'input[name="actualPaymentDateFrom"]',
            "#actualPaymentDateFrom input",
            "#actualPaymentDateFrom",
            'input[placeholder*="开始"]',
            'input[placeholder*="起始"]',
            'input[id*="DateFrom"]',
        ],
        # 结束日期输入框
        "date_to": [
            'input[name="actualPaymentDateTo"]',
            "#actualPaymentDateTo input",
            "#actualPaymentDateTo",
            'input[placeholder*="结束"]',
            'input[id*="DateTo"]',
        ],
        # 申请日期（applyDate）起始/结束 —— 付款池记录按申请日期筛选
        # 注：实际支付日期(actualPaymentDate)在未支付前为空，需用申请日期定位在池记录
        "apply_date_from": [
            'input[name="applyDateFrom"]',
            "#applyDateFrom input",
            "#applyDateFrom",
            'input[id*="ApplyDateFrom"]',
        ],
        "apply_date_to": [
            'input[name="applyDateTo"]',
            "#applyDateTo input",
            "#applyDateTo",
            'input[id*="ApplyDateTo"]',
        ],
        # 业务来源下拉框
        "business_source": ['select[name="sourceDocumentType"]'],
        # 查询按钮
        "query_button": [
            "#paymentFormSearch button#btn_query",
            'form#paymentFormSearch button:has-text("查询")',
            ".searchResetDiv button#btn_query",
            '.searchResetDiv button:has-text("查询")',
            '#paymentFormSearch button[type="submit"]',
            'button:has-text("搜索")',
        ],
        # 重置按钮
        "reset_button": [
            '#paymentFormSearch button:has-text("重置")',
            '.searchResetDiv button:has-text("重置")',
            'form#paymentFormSearch button:has-text("重置")',
            'button:has-text("重置")',
            'button:has-text("清空")',
        ],
    },

    # ---- 表格域：通用表格/分页选择器 ----
    "TABLE": {
        # 分页信息（总记录数）
        "pagination_info": [
            ".pagination-info",
            ".fixed-table-pagination .pagination-info",
            '[class*="pagination-info"]',
            "text=/共\\s*\\d+\\s*条/",
            "text=/总共\\s*\\d+\\s*条/",
            ".el-pagination__total",
            ".ant-pagination-total-text",
        ],
        # 每页显示条数下拉选择器（bootstrap-table）
        "page_size_select": [
            ".fixed-table-pagination .page-list select",
            ".page-list select",
            ".pagination-detail select",
            'select[name="pageSize"]',
            'select[class*="page-size"]',
        ],
        # 表格数据行（Element UI）
        "table_rows_el": [
            ".el-table__body-wrapper tbody tr",
            ".ant-table-tbody tr",
            "table tbody tr",
        ],
        # 表格数据行（Ant Design，同 table_rows_el）
        "table_rows_ant": [
            ".el-table__body-wrapper tbody tr",
            ".ant-table-tbody tr",
            "table tbody tr",
        ],
        # 表格表头
        "table_header": [
            "#payment_table thead th",
            "#payment_table th",
            ".bootstrap-table thead th",
            ".el-table__header-wrapper th",
            ".ant-table-thead th",
            "table thead th",
            '[class*="table"] [class*="header"] th',
            '[class*="table"] [class*="header"] td',
        ],
        # 指定行数据单元格，参数: {row_index}（从1开始）
        "row_data_el": [
            "#payment_table tbody tr:nth-child({row_index}) td",
            ".el-table__body-wrapper tbody tr:nth-child({row_index}) td",
            ".ant-table-tbody tr:nth-child({row_index}) td",
            "table tbody tr:nth-child({row_index}) td",
        ],
        # 下一页按钮
        "next_page": [
            ".page-next .page-link",
            ".fixed-table-pagination .page-next .page-link",
            'a:has-text("下一页")',
            'a:has-text("下 一 页")',
            ".el-pagination .btn-next",
            ".ant-pagination-next .ant-pagination-item-link",
            ".ant-pagination-next",
            'button:has-text("下一页")',
            'button:has-text("下 一 页")',
            'button:has-text("Next")',
            '[class*="pagination"] [class*="next"]',
        ],
        # 指定页码按钮，参数: {page_num}
        "page_number": [
            '.pagination .page-item:has-text("{page_num}")',
            '.fixed-table-pagination .page-item:has-text("{page_num}")',
            '.el-pagination .el-pager li.number:has-text("{page_num}")',
            '.ant-pagination-item:has-text("{page_num}")',
            'a:has-text("{page_num}")',
        ],
        # 页码跳转输入框
        "page_jump_input": [
            ".pagination-jump input.page-input",
            ".fixed-table-pagination input.page-input",
            ".el-pagination .el-pagination__jump input",
            '[class*="pagination"] input[class*="jump"]',
            '[class*="pagination"] input[class*="goto"]',
        ],
        # 页码跳转 GO 按钮
        "page_jump_button": [
            ".pagination-jump .jump-go",
            ".fixed-table-pagination .jump-go",
            "a.jump-go",
            'button:has-text("GO")',
            'button:has-text("Go")',
            'button:has-text("跳转")',
            ".el-pagination .el-pagination__jump button",
            '[class*="pagination"] button[class*="go"]',
        ],
    },

    # ---- 弹窗域：通用弹窗/关闭/遮罩层选择器 ----
    "DIALOG": {
        # 通用关闭按钮
        "close_button": [
            '[class*="detail"] [class*="close"]',
            '[class*="dialog"] [class*="close"]',
            '[class*="modal"] [class*="close"]',
            ".el-dialog__close",
            ".el-dialog__headerbtn",
            ".ant-modal-close",
            ".ant-modal-close-btn",
            'button[aria-label="Close"]',
            'button[aria-label="关闭"]',
            '[class*="close-btn"]',
            '[class*="closeBtn"]',
        ],
        # 详情页关闭按钮（layer/layui 弹窗）
        "detail_close": [
            ".layui-layer-close",
            ".layui-layer-setwin .layui-layer-close",
            ".modal-dialog .close",
            ".el-dialog__close",
            ".ant-modal-close",
            'button[aria-label="Close"]',
            'button[aria-label="关闭"]',
        ],
        # 遮罩层
        "overlay": [
            ".el-overlay",
            ".ant-modal-mask",
            ".v-overlay",
            ".el-dialog__wrapper",
        ],
        # 错误恢复 - 关闭按钮
        "recover_close": [
            "[class*='close'], [class*='modal'] button, .el-dialog__close, .ant-modal-close",
        ],
        # 错误恢复 - 遮罩层
        "recover_overlay": [
            ".el-overlay",
            ".ant-modal-mask",
            ".v-overlay",
        ],
    },

    # ---- 打印域：工单详情打印相关选择器 ----
    "PRINT": {
        # 单据编号所在单元格，参数: {document_no}
        "work_order_cell": [
            'td:has-text("{document_no}")',
            '.el-table__body-wrapper td:has-text("{document_no}")',
            '.ant-table-tbody td:has-text("{document_no}")',
            'table tbody td:has-text("{document_no}")',
            '[class*="cell"]:has-text("{document_no}")',
        ],
        # 包含单据编号的行，参数: {document_no}
        "work_order_row": [
            '.el-table__body-wrapper tbody tr:has-text("{document_no}")',
            '.ant-table-tbody tr:has-text("{document_no}")',
            'table tbody tr:has-text("{document_no}")',
        ],
        # 详情页中验证单据编号的元素，参数: {document_no}
        "verify_detail": [
            ':text("{document_no}")',
            '[class*="detail"] :text("{document_no}")',
            '[class*="dialog"] :text("{document_no}")',
            '[class*="modal"] :text("{document_no}")',
        ],
        # 流程标题
        "process_title": [
            '[class*="detail"] [class*="title"]',
            '[class*="dialog"] [class*="title"]',
            '[class*="modal"] [class*="title"]',
            '[class*="process-title"]',
            '[class*="processTitle"]',
            '[class*="flow-title"]',
            '[class*="flowTitle"]',
            ".el-dialog__title",
            ".ant-modal-title",
            "h2",
            "h3",
            '[class*="title"]:not(title)',
        ],
        # 流水号元素
        "serial_number": [
            '[class*="serial"]',
            '[class*="流水号"]',
            ".el-table__body-wrapper tbody td:nth-child(1)",
            ".ant-table-tbody td:nth-child(1)",
        ],
        # 选中流水号的元素，参数: {serial_no}
        "select_serial": [
            'td:has-text("{serial_no}")',
            '[class*="serial"]:has-text("{serial_no}")',
            '[class*="row"]:has-text("{serial_no}")',
            'tr:has-text("{serial_no}")',
            ':text("{serial_no}")',
        ],
        # 打印按钮
        "print_button": [
            'button:has-text("打印")',
            'button:has-text("打 印")',
            'a:has-text("打印")',
            '[class*="print"]',
            '[class*="Print"]',
            '.el-button--primary:has-text("打印")',
            '.ant-btn-primary:has-text("打印")',
            'button[title="打印"]',
            'a[title="打印"]',
        ],
        # 打印机选项，参数: {printer}
        "printer_option": [
            'option:has-text("{printer}")',
            'select option:has-text("{printer}")',
            '[class*="printer"] :has-text("{printer}")',
        ],
        # 保存/打印确认按钮
        "save_button": [
            'button:has-text("保存")',
            'button:has-text("打印")',
            'button:has-text("Save")',
            'button:has-text("Print")',
            '[class*="print"] button',
        ],
        # 列表页表格标识
        "list_page_table": [
            ".el-table__body-wrapper",
            ".ant-table-tbody",
            "table tbody",
            '[class*="table"]',
        ],
        # 行内第一个单元格（用于双击打开详情）
        "row_first_cell": [
            "td:first-child",
            "td:first-of-type",
            "td:first-child",
            "td:first",
            "td:first-of-type",
            "td:first-child",
            "td:nth-child(1)",
            "td",
        ],
    },

    # ---- 附件域：附件/发票下载相关选择器 ----
    "ATTACHMENT": {
        # 附件区域容器
        "attachment_area": [
            ".attachment-list",
            ".file-list",
            ".enclosure-list",
            "[class*='attachment']",
            "[class*='enclosure']",
            "[class*='file-list']",
        ],
        # 发票区域容器
        "invoice_area": [
            ".invoice-list",
            ".invoice-info",
            "[class*='invoice']",
            "[class*='receipt']",
        ],
        # 附件链接/按钮
        "attachment_link": [
            "a[href]",
            "button:has-text('下载')",
            "span:has-text('下载')",
            "[class*='download']",
            "[class*='file-name']",
            "[class*='file-item']",
        ],
        # 详情页 oDownLoad 附件链接
        "detail_attachment_link": ['a[onclick*="oDownLoad"]'],
        # 申请单链接，参数: {kw}
        "application_link": [
            'a:has-text("{kw}")',
            'button:has-text("{kw}")',
            'span:has-text("{kw}")',
            '[onclick*="viewApply"]',
            '[onclick*="viewApplication"]',
            '[onclick*="applyDetail"]',
        ],
        # 全局搜索附件时的下载链接
        "fallback_download": [
            "a[href*='download']",
            "a[href*='attachment']",
            "a[href*='file']",
            "a[href*='invoice']",
            "[class*='download']:visible",
            "button:has-text('下载'):visible",
        ],
        # 按名称下载附件，参数: {name}
        "download_by_name": [
            "a:has-text('{name}')",
            "button:has-text('{name}')",
            "span:has-text('{name}')",
            "[title='{name}']",
        ],
    },

    # ---- 通用域：跨模块通用选择器 ----
    "COMMON": {
        # 页面 body
        "body": ["body"],
        # 页面内嵌 Iframe
        "iframe": ["iframe"],
    },
}
