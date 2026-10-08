"""银行回单字段解析器 - utils/bank_parsers.py
=========================================

从 receipt_cutter.py 提取的银行特定解析纯函数（2026-08-04 第18轮拆分）。

  parse_boc_fields(text): 解析中国银行回单字段（值在前、标签在后格式）
  parse_ccb_fields(text): 解析建设银行回单字段（块式全称/账号格式）

返回统一 dict 结构:
  {amount, amount_raw, payer, payee, date, receipt_no, remark,
   payer_account, payee_account}

用法:
    from utils.bank_parsers import parse_boc_fields, parse_ccb_fields

作者: AI Agent
日期: 2026-08-04
版本: 1.0
"""

import re

import config
from utils.ledger_utils import to_float


# 从 match_engine 的配置加载银行账号，避免硬编码真实账号
def _load_bank_accounts() -> list[str]:
    """加载示例银行账号（用于建行回单方向判断）。"""
    try:
        from match_engine import BANK_TO_ACCOUNT
        return [v for v in (BANK_TO_ACCOUNT.get('CCB0354'), BANK_TO_ACCOUNT.get('CCB0956')) if v]
    except ImportError:
        return []


def parse_boc_fields(text: str) -> dict:
    """解析中国银行回单字段（值在前、标签在后的特殊格式）

    中行回单格式规律：
      收款回单（示例收钱）:
        收款人账号：<示例账号>
        付款人账号：<对方账号>
        <收款人值>           ← 收款人名称的值
        <付款人值>           ← 付款人名称的值
        收款人名称：          ← 收款人标签
        付款人名称：          ← 付款人标签

      付款回单（示例付钱）:
        付款人账号：<示例账号>
        收款人账号：<对方账号>
        <付款人值>           ← 付款人名称的值
        <收款人值>           ← 收款人名称的值
        付款人名称：          ← 付款人标签
        收款人名称：          ← 收款人标签
    """
    lines = [l.strip() for l in text.split('\n') if l.strip()]

    result = {
        'amount': 0.0, 'amount_raw': '',
        'payer': '', 'payee': '',
        'date': '', 'receipt_no': '', 'remark': '',
        'payer_account': '', 'payee_account': '',
    }

    # 金额
    m = re.search(r'金额[：:]\s*(?:CNY|USD|HKD)?\s*([\d,]+\.?\d{0,2})', text)
    if m:
        result['amount'] = to_float(m.group(1))
        result['amount_raw'] = m.group(0)

    # 日期
    m = re.search(r'日期[：:]\s*(\d{4}年\d{2}月\d{2}日?)', text)
    if m:
        result['date'] = m.group(1)

    # 回单编号
    m = re.search(r'回单编号[：:]\s*([\d]+)', text)
    if m:
        result['receipt_no'] = m.group(1)

    # 付款人账号 / 收款人账号
    m = re.search(r'付款人账号[：:]\s*(\d{8,22})', text)
    if m:
        result['payer_account'] = m.group(1)
    m = re.search(r'收款人账号[：:]\s*(\d{8,22})', text)
    if m:
        result['payee_account'] = m.group(1)

    # ── 中行标签集合 ──
    boc_labels = {
        '客户号', '日期', '收款人账号', '付款人账号',
        '收款人名称', '付款人名称', '收款人开户行', '付款人开户行',
        '金额', '人民币', '报文种类', '业务类型', '收支申报号',
        '业务标识号', '业务编号', '发起行行号', '接收行行号',
        '发起行名称', '接收行名称', '入账账号', '入账户名',
        '用途', '附言', '扣账账号', '扣账户名',
        '交易机构', '交易渠道', '交易流水号', '经办',
        '回单编号', '回单验证码', '打印时间', '打印次数',
        '本机构吸收的本外币存款依照《存款保险条例》受到保护。',
        '如您已通过银行网点取得相应纸质回单，请注意核对，勿重复记账！',
        '普通汇款业务不保证实时到账。该回单只能作为汇出银行受理汇款的依据，不能作为该笔汇款已转入收款人账户的证明。',
        '次',
    }

    def is_label(ln: str) -> bool:
        return ln.endswith('：') or ln.endswith(':') or ln in boc_labels or ln.startswith('国内支付业务')

    def is_account_or_label_line(ln: str) -> bool:
        """检测行是否是账号行或标签行（应从名称收集中排除）"""
        if not ln:
            return True
        # 显式的标签行
        if ln in boc_labels:
            return True
        # 以常见标签关键词开头且包含：
        label_starts = ['收款人账号', '付款人账号', '客户号', '日期',
                      '收款人名称', '付款人名称', '收款人开户行', '付款人开户行',
                      '发起行行号', '接收行行号', '发起行名称', '接收行名称',
                      '入账账号', '入账户名', '扣账账号', '扣账户名',
                      '业务标识号', '业务编号', '交易流水号', '交易机构',
                      '交易渠道', '回单编号', '回单验证码', '打印时间',
                      '报文种类', '业务类型', '收支申报号', '用途', '附言',
                      '人民币', '金额']
        for ls in label_starts:
            if ln.startswith(ls) and '：' in ln:
                return True
        return False

    def is_bank_name(ln: str) -> bool:
        bank_keywords = ['银行', '支行', '营业部', '分行', '储蓄所', '分理处']
        return any(k in ln for k in bank_keywords)

    def is_account_no(ln: str) -> bool:
        return ln.replace(' ', '').isdigit() and len(ln) >= 4

    def is_valid_name(ln: str) -> bool:
        if not ln:
            return False
        if is_account_or_label_line(ln) or is_label(ln) or is_bank_name(ln) or is_account_no(ln):
            return False
        if len(ln) < 2:
            return False
        return True

    # ── 付款人/收款人解析（值在标签前，连续两行配对）──
    # 中行格式规律（两种回单统一）：
    #   <名称值1>            ← 对应第一个名称标签
    #   <名称值2>            ← 对应第二个名称标签
    #   <名称标签1>          ← 值2在标签1的上一行
    #   <名称标签2>          ← 值1在标签1的上两行
    #
    # 收款回单: 标签顺序=收款人名称, 付款人名称
    #   值1=收款人(上两行), 值2=付款人(上一行)
    # 付款回单: 标签顺序=付款人名称, 收款人名称
    #   值1=付款人(上两行), 值2=收款人(上一行)

    name_label_indices = []
    for i, line in enumerate(lines):
        if line in ('收款人名称：', '付款人名称：'):
            name_label_indices.append(i)

    if len(name_label_indices) >= 2:
        first_label_idx = name_label_indices[0]

        # ── 收集标签上方紧邻的有效名称行（限制最多取6行） ──
        # 注意：短后缀行（如"司"、"公司"）可能中断收集，需要跳过
        suffix_words = ['分公司', '支行', '营业部', '分理处', '储蓄所', '司', '公司', '部门']
        name_lines: list[str] = []
        for j in range(first_label_idx - 1, max(-1, first_label_idx - 7), -1):
            if is_valid_name(lines[j]):
                name_lines.insert(0, lines[j])
            elif (len(lines[j]) <= 4 and not is_account_no(lines[j])
                  and not is_label(lines[j]) and not is_bank_name(lines[j])
                  and any(lines[j] == w or lines[j].endswith(w) for w in suffix_words)):
                # 短后缀行：跳过但不中断（后续合并到前一行）
                name_lines.insert(0, lines[j])
            elif is_account_or_label_line(lines[j]) or is_label(lines[j]) or is_bank_name(lines[j]):
                break  # 遇到明确的非名称行才停
            # 其他行（如空行）跳过但不中断

        # ── 智能合并短后缀行（如"分公司"、"司"）到前一行 ──
        suffix_words = ['分公司', '支行', '营业部', '分理处', '储蓄所', '司', '公司', '部门']
        merged: list[str] = []
        for ln in name_lines:
            if (len(ln) <= 6 and not is_account_no(ln)
                    and any(ln == w or ln.endswith(w) for w in suffix_words)
                    and merged):
                merged[-1] = merged[-1] + ln
            else:
                merged.append(ln)

        # ── 按位置分配两个名称 ──
        # 通常前一半是第一个名称，后一半是第二个名称
        n = len(merged)
        if n >= 2:
            mid = n // 2
            first_value = ''.join(merged[:mid]) if n > 2 else merged[0]
            second_value = ''.join(merged[mid:]) if n > 2 else merged[1]

            first_label = lines[first_label_idx]
            if first_label == '收款人名称：':
                result['payee'] = first_value
                result['payer'] = second_value
            else:
                result['payer'] = first_value
                result['payee'] = second_value

    elif len(name_label_indices) == 1:
        idx = name_label_indices[0]
        label = lines[idx]
        # 收集标签上方的名称行
        name_lines = []
        for j in range(idx - 1, -1, -1):
            if is_valid_name(lines[j]):
                name_lines.insert(0, lines[j])
            else:
                break
        if name_lines:
            value = name_lines[-1]  # 取最靠近标签的那行
            if label == '收款人名称：':
                result['payee'] = value
            else:
                result['payer'] = value

    # ── 备注/附言（值在标签前）──
    # "仟领八九月份房租" → "附言："
    # 但"用途："前也可能有值
    for i, line in enumerate(lines):
        if line == '附言：':
            # 先向上找
            for j in range(i - 1, -1, -1):
                if is_label(lines[j]):
                    break
                if is_valid_name(lines[j]) and not is_account_no(lines[j]):
                    result['remark'] = lines[j]
                    break
            # 如果上面没找到，向下找
            if not result['remark']:
                for j in range(i + 1, len(lines)):
                    if not is_label(lines[j]) and lines[j] and not is_account_no(lines[j]) and not is_bank_name(lines[j]):
                        result['remark'] = lines[j]
                        break
            break

    # 如果备注是"交易机构：xxx"这种格式，清理掉
    if result['remark'] and '：' in result['remark']:
        result['remark'] = ''

    return result

def parse_ccb_fields(text: str) -> dict:
    """解析建设银行回单字段。

    建行回单格式特点：
    - 每笔回单以 "No：xxxx" + "中国建设银行单位客户专用回单" 开头
    - 付款人/收款人信息以块形式排列：全称、账号、开户行
    - 金额格式：（小写）￥xx,xxx.xx
    - 日期在流水号后面：年/月/日 分别占一行
    - 用途在 "用 途" 标签后
    - 特殊类型："电子缴税付款凭证" (税款回单)

    付款/收款判断：
    - 借方回单(付款人回单)：示例是付款人(账号=示例账号)，对方是收款人
    - 贷方回单(收款人回单)：示例是收款人(账号=示例账号)，对方是付款人
    - 电子缴税凭证：示例是付款人，收款人是国税局
    """
    result = {
        'amount': 0.0, 'amount_raw': '',
        'payer': '', 'payee': '',
        'date': '', 'receipt_no': '', 'remark': '',
        'payer_account': '', 'payee_account': '',
    }

    # ── 金额提取 ──
    # 优先级: （小写）￥xxx > 合计金额 ￥xxx > 小写（合计）金额：￥xxx
    m = re.search(r'（小写）\s*￥\s*([\d,]+\.?\d{0,2})', text)
    if not m:
        m = re.search(r'合计金额\s*\n.*?￥\s*([\d,]+\.?\d{0,2})', text)
    if not m:
        m = re.search(r'小写[（(]合计[）)]金额[：:]\s*￥\s*([\d,]+\.?\d{0,2})', text)
    # 兜底: ￥xxx 靠近金额标签
    if not m:
        m = re.search(r'(?:金额|合计).*?￥\s*([\d,]+\.?\d{0,2})', text, re.DOTALL)
    if m:
        result['amount'] = to_float(m.group(1))
        result['amount_raw'] = m.group(0)

    # ── 日期提取：从流水号后面的 年/月/日 行 ──
    # 格式: 流水号：xxx\n年\n月\n日\n2026\n04\n10
    m = re.search(r'流水号[：:]\s*\S+\s*\n\s*年\s*\n\s*月\s*\n\s*日\s*\n\s*(\d{4})\s*\n\s*(\d{2})\s*\n\s*(\d{2})', text)
    if not m:
        # 备用：转账日期：\n年\n月\n日\n2026\n04\n10
        m = re.search(r'转账日期[：:]\s*\n\s*年\s*\n\s*月\s*\n\s*日\s*\n\s*(\d{4})\s*\n\s*(\d{2})\s*\n\s*(\d{2})', text)
    if m:
        result['date'] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

    # ── 回单编号：No：xxxx ──
    m = re.search(r'No[：:]\s*(\S+)', text)
    if m:
        result['receipt_no'] = m.group(1).strip()

    # ── 备注/用途 ──
    m = re.search(r'用\s*途\s*\n\s*(.+?)(?:\n|打印柜员)', text)
    if m:
        result['remark'] = m.group(1).strip()
    # 税款凭证的税种
    if not result['remark']:
        m = re.search(r'税[（(]费[）)]种名称\s*\n(.+?)(?:\n|$)', text)
        if m:
            result['remark'] = f"税款: {m.group(1).strip()}"

    # ── 示例账号识别 ──
    # 从 match_engine 的配置加载银行账号，避免硬编码真实账号
    try:
        from match_engine import BANK_TO_ACCOUNT
        yt_accounts = [v for v in (BANK_TO_ACCOUNT.get('CCB0354'), BANK_TO_ACCOUNT.get('CCB0956')) if v]
    except ImportError:
        yt_accounts = []
    yt_account_found = None
    for acc in yt_accounts:
        if acc in text:
            yt_account_found = acc
            break

    # ── 账号提取（从 "账 号" / "账\s*号" 行提取）──
    # 建行格式：账 号\n<账号1>\n... 账 号\n<账号2>
    # 第一个账号对应付款人区块，第二个对应收款人区块
    account_matches = re.findall(r'账\s*号\s*\n\s*(\d{10,22})', text)
    if len(account_matches) >= 2:
        result['payer_account'] = account_matches[0]
        result['payee_account'] = account_matches[1]
    elif len(account_matches) == 1:
        # 只找到一个账号，根据示例账号判断归属
        if yt_account_found:
            if account_matches[0] in yt_accounts:
                result['payer_account'] = account_matches[0]
            else:
                result['payee_account'] = account_matches[0]
        else:
            result['payer_account'] = account_matches[0]
    # 如果正则未匹配但找到了示例账号，补全付款人账号
    if yt_account_found and not result['payer_account']:
        result['payer_account'] = yt_account_found

    # ── 全称提取（从 "全 称" 块中提取名称）──
    # 建行格式：全 称\n<名称1>\n收/付 款 人\n全 称\n<名称2>
    names = re.findall(r'全\s*称\s*\n\s*(.+?)(?:\n|\s*收|\s*付)', text)
    names_clean = [n.strip() for n in names if n.strip() and '账' not in n and '号' not in n]

    # 新版式兼容：付款人全称：/收款人全称： 同行冒号格式
    # （凭证字号版式回单，如「付款人全称：示例商业管理有限公司」）
    inline_labelled = False
    if not names_clean:
        inline_payer = re.search(r'付\s*款\s*人\s*全\s*称\s*[：:]\s*(\S+)', text)
        inline_payee = re.search(r'收\s*款\s*人\s*全\s*称\s*[：:]\s*(\S+)', text)
        if inline_payer or inline_payee:
            inline_labelled = True  # 名称已带角色标签，跳过后续按位置推断
            names_clean = []
            if inline_payer:
                names_clean.append(inline_payer.group(1).strip())
            if inline_payee:
                names_clean.append(inline_payee.group(1).strip())
            # 该版式名称已明确标注付款人/收款人，直接落位（无需按账号位置推断）
            if inline_payer:
                result['payer'] = inline_payer.group(1).strip()
            if inline_payee:
                result['payee'] = inline_payee.group(1).strip()
            inline_payer_account = re.search(
                r'付\s*款\s*人\s*账\s*号\s*[：:]\s*(\d{10,22})', text)
            inline_payee_account = re.search(
                r'收\s*款\s*人\s*账\s*号\s*[：:]\s*(\d{10,22})', text)
            if inline_payer_account:
                result['payer_account'] = inline_payer_account.group(1)
            if inline_payee_account:
                result['payee_account'] = inline_payee_account.group(1)

    # ── 电子缴税付款凭证 特殊处理 ──
    if '电子缴税付款凭证' in text:
        result['payer'] = config.COMPANY_FULL_NAME
        result['payee'] = '国税局'
        # 从 "征收机关名称" 提取更详细的收款人信息
        m = re.search(r'征收机关名称[（(]委托方[）)][：:]\s*(.+?)(?:\n|$)', text)
        if m:
            result['remark'] = f"税款缴纳: {m.group(1).strip()}"
        else:
            result['remark'] = '税款缴纳'
        # 从小写合计金额提取
        m = re.search(r'小写[（(]合计[）)]金额[：:]\s*￥\s*([\d,]+\.?\d{0,2})', text)
        if m:
            result['amount'] = to_float(m.group(1))
            result['amount_raw'] = m.group(0)
        result['receipt_no'] = result.get('receipt_no', '') or '税款凭证'
        return result

    # ── 判断借方/贷方（付款/收款）──
    # 注意：建行PDF中"借方回单"/"贷方回单"可能被竖排拆分为单字换行
    # （如"贷\n方\n回\n单"），因此用允许空白字符的正则匹配。
    is_debit = bool(re.search(r'借\s*方\s*回\s*单', text)) or bool(re.search(r'付\s*款\s*人\s*回\s*单', text))
    is_credit = bool(re.search(r'贷\s*方\s*回\s*单', text)) or bool(re.search(r'收\s*款\s*人\s*回\s*单', text))

    if yt_account_found:
        # 找出示例账号所在位置：在"全称"块之前还是之后

        if inline_labelled:
            # 名称已按标签精确落位，无需按账号位置推断
            pass
        elif len(names_clean) >= 2:
            # 第1个全称通常对应第1组账号（在"付款人"区块），第2个全称对应"收款人"区块
            # 借方回单：示例是付款人 → 第1个名称是示例，第2个是对方
            # 贷方回单：示例是收款人 → 第2个名称是示例，第1个是对方
            if is_debit:
                result['payer'] = names_clean[0] if len(names_clean) > 0 else ''
                result['payee'] = names_clean[1] if len(names_clean) > 1 else ''
            elif is_credit:
                result['payer'] = names_clean[0] if len(names_clean) > 0 else ''
                result['payee'] = names_clean[1] if len(names_clean) > 1 else ''
            else:
                # 无法判断方向，按常见模式：第1个是付款人
                result['payer'] = names_clean[0] if len(names_clean) > 0 else ''
                result['payee'] = names_clean[1] if len(names_clean) > 1 else ''
        elif len(names_clean) == 1:
            result['payer'] = names_clean[0]
            result['payee'] = config.COMPANY_FULL_NAME
    else:
        # 无示例账号，简单分配（inline_labelled 时已落位，跳过）
        if not inline_labelled:
            if len(names_clean) >= 2:
                result['payer'] = names_clean[0]
                result['payee'] = names_clean[1]
            elif len(names_clean) == 1:
                result['payer'] = names_clean[0]

    return result

