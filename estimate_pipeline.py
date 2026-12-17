import logging
import math
from markup_rules import line_amount
import re
from typing import Dict, Iterable, List, Optional, Tuple

import pandas as pd


LOGGER = logging.getLogger(__name__)


OUTPUT_COLUMNS = [
    "No",
    "見積元",
    "品名",
    "数量",
    "単位",
    "原価単価",
    "原価金額",
    "上乗せ額",
    "見積単価",
    "見積金額",
    "備考",
]

QUOTE_SHEET_NAME = "見積書"
WORK_SUMMARY_SHEET_NAME = "工事別まとめ"
DETAIL_SHEET_NAME = "明細データ"

QUOTE_SUMMARY_COLUMNS = [
    "No",
    "工事項目",
    "仕様",
    "数量",
    "単位",
    "単価",
    "金額",
    "備考",
]

NUMBERS_OUTPUT_COLUMNS = [
    "No",
    "工事品目",
    "仕様",
    "数量",
    "単位",
    "単価",
    "金額",
    "備考",
]

SIMPLE_DETAIL_COLUMNS = [
    "商品名・工事名",
    "数量",
    "単位",
    "単価（円）",
    "金額（円）",
    "備考",
]

COPY_TABLE_COLUMNS = ["工事項目", "数量", "単位", "単価（円）", "金額（円）", "備考"]

SUMMARY_ITEM_KEYS = ["工事費内訳", "工事内容のまとめ", "工事項目単位の集計", "summary_items", "work_items", "items", "工事項目"]
EXPENSE_KEYWORDS = ["諸経費", "福利", "厚生", "法定福利", "運搬", "処分", "荷揚げ", "現場管理"]
PREFERRED_MARKUP_KEYWORDS = ["工事", "施工", "補修", "取付", "取り付け", "塗装", "防水", "板金", "屋根", "外壁"]
EXPENSE_MARKUP_KEYWORDS = ["産廃", "経費", "諸経費", "廃材", "処分", "運搬", "クレーン", "高所作業車", "法定福利", "福利", "安全", "養生", "交通費", "雑費"]
LIGHT_WORK_KEYWORDS = ["養生", "清掃", "軽作業"]
MATERIAL_KEYWORDS = ["材料", "材", "鋼鈑", "板", "シート", "面戸", "副資材"]

SUMMARY_KEYWORDS = [
    "小計",
    "合計",
    "消費税",
    "税込",
    "税抜",
    "見積額",
    "見積金額",
    "総合計",
    "内訳合計",
    "改小計",
]

UNKNOWN_VENDOR_NAMES = {"", "不明", "不明な会社", "unknown", "none", "null", "未取得"}
UNKNOWN_DUPLICATE_REL_TOLERANCE = 0.08
UNKNOWN_DUPLICATE_MIN_TOLERANCE = 10000


def normalize_text(value) -> str:
    if value is None:
        return ""
    text = str(value).replace("\n", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()



def source_identity(value):
    """File identity is opaque: never collapse whitespace or Unicode."""
    return "" if value is None else str(value)


def original_source_notes(source):
    """Keep printed conditions verbatim, with their own original and page."""
    name = source_identity(source.get('__source_name', source.get('元ファイル', '')))
    fallback_page = source.get('__page_number', source.get('ページ'))
    notes = source.get('原本備考', [])
    if isinstance(notes, str):
        notes = [notes]
    if not isinstance(notes, list):
        return []
    result = []
    for note in notes:
        if isinstance(note, str):
            text, page = note, fallback_page
        elif isinstance(note, dict):
            if source_identity(note.get('元ファイル', name)) != name:
                continue
            text = note.get('原文')
            page = note.get('ページ', note.get('__page_number', fallback_page))
        else:
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        try:
            number = float(page)
            page = int(number) if number.is_integer() and number > 0 else None
        except (TypeError, ValueError, OverflowError):
            page = None
        item = {'元ファイル': name, 'ページ': page, '原文': text}
        if item not in result:
            result.append(item)
    return result


def parse_money(value) -> Optional[float]:
    text = normalize_text(value)
    if not text:
        return None
    text = text.translate(str.maketrans("０１２３４５６７８９．－−▲△", "0123456789.--__"))
    negative = False
    if "(" in text and ")" in text:
        negative = True
    if "▲" in str(value) or "△" in str(value):
        negative = True
    text = text.replace("_", "")
    text = re.sub(r"[¥￥円,税込税抜]", "", text)
    text = text.replace("−", "-")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    number = float(match.group(0))
    if negative and number > 0:
        number *= -1
    return number


def split_quantity_unit(quantity_value, unit_value: str = "") -> Tuple[Optional[float], str]:
    raw_qty = normalize_text(quantity_value)
    raw_unit = normalize_text(unit_value)
    if not raw_qty:
        return None, raw_unit

    normalized = raw_qty.translate(str.maketrans("０１２３４５６７８９．－，", "0123456789.-,"))
    match = re.match(r"^\s*(-?\d[\d,]*(?:\.\d+)?)\s*(.*)$", normalized)
    if not match:
        return parse_money(raw_qty), raw_unit

    qty = float(match.group(1).replace(",", ""))
    attached_unit = normalize_text(match.group(2))
    unit = attached_unit or raw_unit
    return qty, unit


def _first_present(record: Dict, keys: Iterable[str], default=""):
    for key in keys:
        if key in record and record.get(key) not in (None, ""):
            return record.get(key)
    return default


def _is_unknown_vendor(vendor: str) -> bool:
    return normalize_text(vendor).lower() in UNKNOWN_VENDOR_NAMES


def _record_vendor(record: Dict) -> str:
    return normalize_text(_first_present(record, ["見積元", "見積作成会社", "会社名", "発行会社", "vendor"], "不明")) or "不明"


def _record_source_pdf(record: Dict) -> str:
    return source_identity(_first_present(record, ["__source_name", "source_pdf", "元ファイル", "source"], ""))


def _record_text_range(record: Dict) -> str:
    text_range = normalize_text(_first_present(
        record,
        ["抽出元テキスト範囲", "text_range", "source_text_range", "抽出範囲", "source_snippet"],
        "",
    ))
    if text_range:
        return text_range[:180]
    page = _first_present(record, ["__page_number", "ページ", "page"], "")
    name = normalize_text(_first_present(record, ["品名", "項目名", "工事品目", "名称・内容", "名称", "商品名・工事名"], ""))
    amount = _first_present(record, ["原価金額", "金額", "amount"], "")
    parts = []
    if page not in (None, ""):
        parts.append(f"page={page}")
    if name:
        parts.append(f"item={name[:80]}")
    if amount not in (None, ""):
        parts.append(f"amount={amount}")
    return " / ".join(parts)


def _records_amount_total(records: List[Dict]) -> int:
    total = 0
    for record in records:
        name = normalize_text(_first_present(record, ["品名", "項目名", "工事品目", "名称・内容", "名称", "商品名・工事名"]))
        if name and _is_summary_name(name):
            continue
        amount = parse_money(_first_present(record, ["原価金額", "金額", "amount"]))
        if amount is not None:
            total += int(round(amount))
    return total


def _records_declared_amount(records: List[Dict], keys: Iterable[str]) -> Optional[int]:
    for record in records:
        value = parse_money(_first_present(record, keys))
        if value is not None:
            return int(round(value))
    return None


def _amounts_are_near(left: Optional[int], right: Optional[int]) -> bool:
    if left is None or right is None:
        return False
    if left == right:
        return True
    larger = max(abs(left), abs(right))
    if larger <= 0:
        return False
    tolerance = max(UNKNOWN_DUPLICATE_MIN_TOLERANCE, int(round(larger * UNKNOWN_DUPLICATE_REL_TOLERANCE)))
    return abs(left - right) <= tolerance


def deduplicate_estimate_records(records: List[Dict]) -> Tuple[List[Dict], List[Dict]]:
    """同一PDF内で会社名付き見積と近い金額の「不明」見積を二重集計しない。"""
    groups: Dict[Tuple[str, str], List[Dict]] = {}
    for record in records or []:
        if not isinstance(record, dict):
            continue
        source_pdf = _record_source_pdf(record)
        company_name = _record_vendor(record)
        groups.setdefault((source_pdf, company_name), []).append(record)

    group_infos: List[Dict] = []
    for (source_pdf, company_name), group_records in groups.items():
        subtotal = _records_declared_amount(group_records, ["PDF小計", "見積税抜合計", "小計", "税抜合計"])
        detail_total = _records_amount_total(group_records)
        subtotal_ex_tax = subtotal if subtotal is not None else detail_total
        total_in_tax = _records_declared_amount(group_records, ["税込合計", "合計", "総合計"])
        text_ranges = []
        for record in group_records[:3]:
            text_range = _record_text_range(record)
            if text_range:
                text_ranges.append(text_range)
        group_infos.append({
            "source_pdf名": source_pdf,
            "company_name": company_name,
            "subtotal_ex_tax": subtotal_ex_tax,
            "total_in_tax": total_in_tax,
            "抽出元テキスト範囲": " | ".join(text_ranges),
            "records": group_records,
            "excluded": False,
            "duplicate_reason": "",
            "duplicate_of": "",
        })

    named_by_pdf: Dict[str, List[Dict]] = {}
    for info in group_infos:
        if not _is_unknown_vendor(info["company_name"]):
            named_by_pdf.setdefault(info["source_pdf名"], []).append(info)

    excluded_ids = set()
    for info in group_infos:
        if not _is_unknown_vendor(info["company_name"]):
            continue
        duplicate_of = None
        for named in named_by_pdf.get(info["source_pdf名"], []):
            if (
                _amounts_are_near(info["subtotal_ex_tax"], named["subtotal_ex_tax"])
                or _amounts_are_near(info["subtotal_ex_tax"], named["total_in_tax"])
                or _amounts_are_near(info["total_in_tax"], named["subtotal_ex_tax"])
                or _amounts_are_near(info["total_in_tax"], named["total_in_tax"])
            ):
                duplicate_of = named
                break
        if duplicate_of:
            info["excluded"] = True
            info["duplicate_of"] = duplicate_of["company_name"]
            info["duplicate_reason"] = "same_pdf_unknown_near_named_amount"
            for record in info["records"]:
                excluded_ids.add(id(record))

    filtered = [record for record in records or [] if id(record) not in excluded_ids]
    debug_rows = []
    for info in group_infos:
        row = {
            "source_pdf名": info["source_pdf名"],
            "company_name": info["company_name"],
            "subtotal_ex_tax": info["subtotal_ex_tax"],
            "total_in_tax": info["total_in_tax"],
            "抽出元テキスト範囲": info["抽出元テキスト範囲"],
            "重複判定で除外": info["excluded"],
            "duplicate_of": info["duplicate_of"],
            "duplicate_reason": info["duplicate_reason"],
        }
        debug_rows.append(row)
        LOGGER.info(
            "estimate_dedupe source_pdf=%s company=%s subtotal_ex_tax=%s total_in_tax=%s text_range=%s excluded=%s duplicate_of=%s reason=%s",
            row["source_pdf名"],
            row["company_name"],
            row["subtotal_ex_tax"],
            row["total_in_tax"],
            row["抽出元テキスト範囲"],
            row["重複判定で除外"],
            row["duplicate_of"],
            row["duplicate_reason"],
        )
    return filtered, debug_rows


def split_extraction_payload(payload, source_name: str = "", page_number: Optional[int] = None) -> Tuple[List[Dict], List[Dict]]:
    """AI応答を summary_data と detail_data に分離する。旧配列形式も受け入れる。"""
    if isinstance(payload, list):
        records=[]
        for item in payload:
            if not isinstance(item,dict):continue
            record=dict(item)
            if source_name:record['__source_name']=source_name
            if page_number is not None:record['__page_number']=page_number
            records.append(record)
        return [], records
    if not isinstance(payload, dict):
        return [], []

    summary_sources: List[Dict] = []
    detail_records: List[Dict] = []

    page_role = normalize_text(_first_present(payload, ["page_role", "role", "ページ種別"]))
    summary_data = _first_present(payload, ["summary_data", "summary", "見積表紙", "一式表", "工事費内訳"], None)
    if isinstance(summary_data,list):
        for item in summary_data:
            if not isinstance(item,dict):continue
            summary=dict(item)
            if source_name:summary['__source_name']=source_name
            if page_number is not None:summary['__page_number']=page_number
            summary.setdefault('__page_role','cover_summary_page')
            summary_sources.append(summary)
    elif isinstance(summary_data, dict):
        summary_data = dict(summary_data)
        if page_role:
            summary_data.setdefault("__page_role", page_role)
        if source_name:
            summary_data["__source_name"] = source_name
        if page_number is not None:
            summary_data["__page_number"] = page_number
        summary_sources.append(summary_data)
    elif page_role in ("cover_summary_page", "summary_page") and payload:
        summary_source = dict(payload)
        if source_name:
            summary_source["__source_name"] = source_name
        if page_number is not None:
            summary_source["__page_number"] = page_number
        summary_sources.append(summary_source)

    for key in ("detail_data", "details", "明細データ", "工事明細", "records"):
        value = payload.get(key)
        if isinstance(value, list):
            for item in value:
                if not isinstance(item, dict):
                    continue
                record = dict(item)
                if source_name:
                    record["__source_name"] = source_name
                if page_number is not None:
                    record["__page_number"] = page_number
                detail_records.append(record)

    return summary_sources, detail_records


def _source_vendor(source: Dict) -> str:
    return normalize_text(_first_present(
        source,
        ["見積元", "見積作成会社", "会社名", "発行会社", "vendor", "__source_name"],
        "",
    ))


def _coerce_summary_item(item: Dict, source_vendor: str = "", source_name: str = "", page_number: Optional[int] = None) -> Optional[Dict]:
    if not isinstance(item, dict):
        return None
    name = normalize_text(_first_present(item, ["工事項目", "項目名", "品名", "name", "label"]))
    amount = parse_money(_first_present(item, ["金額", "amount", "小計", "税抜金額"]))
    if not name or amount is None:
        return None
    vendor = normalize_text(_first_present(item, ["見積元", "見積作成会社", "会社名", "vendor"], source_vendor))
    return {
        "見積元": vendor,
        "元ファイル": source_name,
        "ページ": page_number,
        "工事項目": name,
        "仕様": normalize_text(_first_present(item, ["仕様", "備考", "摘要"], "")),
        "数量": _first_present(item, ["数量"], 1) or 1,
        "単位": normalize_text(_first_present(item, ["単位"], "式")) or "式",
        "単価": int(round(amount)),
        "金額": int(round(amount)),
        "備考": normalize_text(_first_present(item, ["備考", "摘要"], "")),
    }


def normalize_summary_data(summary_sources: List[Dict]) -> Dict:
    merged: Dict = {}
    items: List[Dict] = []
    normalized_sources: List[Dict] = []
    page_roles: List[str] = []
    subtotal_checks_by_source: Dict = {}

    for source in summary_sources or []:
        if not isinstance(source, dict):
            continue
        from source_sections import reconcile_printed_totals
        source = reconcile_printed_totals(source)
        source_vendor = _source_vendor(source)
        source_name = source_identity(source.get("__source_name", ""))
        page_number = source.get("__page_number")
        role = normalize_text(_first_present(source, ["__page_role", "page_role", "role", "ページ種別"]))
        if role:
            page_roles.append(role)
        source_items: List[Dict] = []
        source_notes = original_source_notes(source)
        annotation_review = source.get('annotation_review')
        if not isinstance(annotation_review, dict):
            annotation_review = None
        for key, value in source.items():
            if str(key).startswith("__"):
                continue
            if value not in (None, "", []):
                merged.setdefault(key, value)
        for key in SUMMARY_ITEM_KEYS:
            value = source.get(key)
            if isinstance(value, list):
                for item in value:
                    coerced = _coerce_summary_item(item, source_vendor, source_name, page_number)
                    if coerced:
                        items.append(coerced)
                        source_items.append(coerced)
        subtotal_checks = source.get("__subtotal_checks")
        if isinstance(subtotal_checks, list) and subtotal_checks:
            subtotal_checks_by_source.setdefault(source_name, []).extend(subtotal_checks)
        if source_items or source_notes or annotation_review or any(source.get(key) not in (None, "", []) for key in ("小計", "改小計", "消費税", "工事費計", "工事名称", "工事名", "件名", "project_name")):
            normalized_sources.append({
                "見積元": source_vendor,
                "元ファイル": source_name,
                "ページ": page_number,
                "ページ種別": role,
                "見積区分確認": bool(source.get("__quote_scope_verified")),
                "工事名称": normalize_text(_first_present(source, ["工事名称", "工事名", "件名", "project_name"], "")),
                "工事項目": source_items,
                "表紙集計照合": source.get("表紙集計照合", []),
                "原本合計根拠": source.get("原本合計根拠"),
                "OCR要約の照合": source.get("OCR要約の照合", []),
                "原本備考": source_notes,
                "annotation_review": dict(annotation_review) if annotation_review else None,
                "小計": parse_money(_first_present(source, ["小計", "subtotal"])),
                "端数調整": parse_money(_first_present(source, ["端数調整", "端末調整", "調整額", "rounding_adjustment"])),
                "改小計": parse_money(_first_present(source, ["改小計", "税抜合計", "revised_subtotal"])),
                "消費税": parse_money(_first_present(source, ["消費税", "税額", "tax"])),
                "工事費計": parse_money(_first_present(source, ["工事費計", "税込合計", "総合計", "total"])),
                "金額の要確認箇所": source.get("金額の要確認箇所", []),
            })

    return {
        "宛名": normalize_text(_first_present(merged, ["宛名", "提出先", "御中", "client_name"], "")),
        "工事名称": normalize_text(_first_present(merged, ["工事名称", "工事名", "件名", "project_name"], "")),
        "工事場所": normalize_text(_first_present(merged, ["工事場所", "施工場所", "場所", "site_address"], "")),
        "支払条件": normalize_text(_first_present(merged, ["支払条件", "payment_terms"], "")),
        "有効期限": normalize_text(_first_present(merged, ["有効期限", "見積有効期限", "valid_until"], "")),
        "見積担当": normalize_text(_first_present(merged, ["見積担当", "担当", "estimator"], "")),
        "工事金額": parse_money(_first_present(merged, ["工事金額", "見積金額", "工事費計", "税込合計", "total"])),
        "小計": parse_money(_first_present(merged, ["小計", "subtotal"])),
        "端数調整": parse_money(_first_present(merged, ["端数調整", "端末調整", "調整額", "rounding_adjustment"])),
        "改小計": parse_money(_first_present(merged, ["改小計", "税抜合計", "revised_subtotal"])),
        "消費税": parse_money(_first_present(merged, ["消費税", "税額", "tax"])),
        "工事費計": parse_money(_first_present(merged, ["工事費計", "税込合計", "総合計", "total"])),
        "工事項目": items,
        "summary_sources": normalized_sources,
        "page_roles": page_roles,
        "subtotal_checks_by_source": subtotal_checks_by_source,
    }


def _assign_unique_source_heading(records, summary_sources):
    """Reuse a sole printed heading, never infer a trade from its price/title."""
    output=[dict(r) for r in records]
    for source in {_record_source_pdf(r) for r in output}:
        summaries=[s for s in summary_sources if isinstance(s,dict)
                   and source_identity(s.get('__source_name',''))==source]
        scoped=[s for s in summaries if s.get('__page_role')=='cover_summary_page'
                or (s.get('__page_role')=='summary_page' and s.get('__quote_scope_verified'))]
        pages=sorted({int(p) for s in scoped for p in [parse_money(s.get('__page_number'))]
                      if p is not None and p>=1 and float(p).is_integer()})
        groups=[]
        if len(pages)>1:
            for index,page in enumerate(pages):
                end=pages[index+1] if index+1<len(pages) else float('inf')
                rows=[r for r in output if _record_source_pdf(r)==source
                      and (p:=parse_money(r.get('__page_number'))) is not None
                      and float(p).is_integer() and page<=p<end]
                selected=[s for s in scoped if parse_money(s.get('__page_number'))==page]
                groups.append((rows,selected))
        else:
            groups.append(([r for r in output if _record_source_pdf(r)==source],summaries))
        for rows,selected in groups:
            headings={normalize_text(_first_present(item,['工事項目','品名','工事品目','名称']))
                      for s in selected for key in SUMMARY_ITEM_KEYS
                      for item in (s.get(key) if isinstance(s.get(key),list) else [])
                      if isinstance(item,dict)}
            headings.discard('')
            if len(headings)!=1 or not rows:continue
            heading=next(iter(headings))
            if heading in ('工事','一式','明細','小計','合計','未分類','不明'):continue
            if not all(heading in normalize_text(r.get('品名','')) for r in rows):continue
            for row in rows:
                if normalize_text(row.get('工事種別','')) in ('','未分類','不明'):
                    row['工事種別']=heading
                    row['__assigned_trade_from_summary']=True
    return output


def assign_unknown_vendors_to_pdf_vendor(records: List[Dict], summary_sources: List[Dict]) -> Tuple[List[Dict], List[Dict]]:
    """同一PDF内に会社名付き見積がある場合、不明明細をその業者の明細として扱う。"""
    named_by_pdf: Dict[str, List[str]] = {}
    summary_named_by_pdf: Dict[str, List[str]] = {}
    final_summary_named_by_pdf: Dict[str, List[str]] = {}
    scoped_vendors: Dict[str, Dict[int, List[str]]] = {}

    for source in summary_sources or []:
        if not isinstance(source, dict):
            continue
        from source_sections import reconcile_printed_totals
        source = reconcile_printed_totals(source)
        source_pdf = source_identity(source.get("__source_name", ""))
        # A filename is useful as a display fallback, never as an issuer name.
        vendor = _record_vendor(source)
        role = normalize_text(_first_present(source, ["__page_role", "page_role", "role", "ページ種別"]))
        page=parse_money(source.get('__page_number'))
        if (source_pdf and page is not None and page>=1 and float(page).is_integer()
                and (role=='cover_summary_page' or (role=='summary_page' and source.get('__quote_scope_verified')))):
            page_vendors=scoped_vendors.setdefault(source_pdf,{}).setdefault(int(page),[])
            if not _is_unknown_vendor(vendor) and vendor not in page_vendors:page_vendors.append(vendor)
        if source_pdf and vendor and not _is_unknown_vendor(vendor):
            named_by_pdf.setdefault(source_pdf, [])
            if vendor not in named_by_pdf[source_pdf]:
                named_by_pdf[source_pdf].append(vendor)
            # 内訳ページの見出しを会社名と誤読した候補は、PDF全体の見積元決定に使わない。
            if role != "detail_page":
                summary_named_by_pdf.setdefault(source_pdf, [])
                if vendor not in summary_named_by_pdf[source_pdf]:
                    summary_named_by_pdf[source_pdf].append(vendor)
            subtotal = parse_money(_first_present(source, ["改小計", "税抜合計", "小計", "subtotal"]))
            explicit_tax = parse_money(_first_present(source, ["消費税", "税額", "tax"]))
            explicit_total = parse_money(_first_present(source, ["工事費計", "税込合計", "総合計", "total"]))
            explicit_rounding = parse_money(_first_present(source, ["端数調整", "端末調整", "調整額", "rounding_adjustment"]))
            has_final_evidence = (
                role == "cover_summary_page"
                or explicit_tax is not None
                or explicit_rounding is not None
                or (explicit_total is not None and subtotal is not None and int(round(explicit_total)) != int(round(subtotal)))
            )
            if has_final_evidence:
                final_summary_named_by_pdf.setdefault(source_pdf, [])
                if vendor not in final_summary_named_by_pdf[source_pdf]:
                    final_summary_named_by_pdf[source_pdf].append(vendor)

    for record in records or []:
        if not isinstance(record, dict):
            continue
        source_pdf = _record_source_pdf(record)
        vendor = _record_vendor(record)
        if source_pdf and vendor and not _is_unknown_vendor(vendor):
            named_by_pdf.setdefault(source_pdf, [])
            if vendor not in named_by_pdf[source_pdf]:
                named_by_pdf[source_pdf].append(vendor)

    reassigned: List[Dict] = []
    debug_rows: List[Dict] = []
    for record in records or []:
        if not isinstance(record, dict):
            continue
        out = dict(record)
        source_pdf = _record_source_pdf(out)
        original_vendor = _record_vendor(out)
        candidates = named_by_pdf.get(source_pdf, [])
        summary_candidates = summary_named_by_pdf.get(source_pdf, [])
        final_summary_candidates = final_summary_named_by_pdf.get(source_pdf, [])
        assigned_vendor = original_vendor
        boundaries=scoped_vendors.get(source_pdf,{})
        page=parse_money(out.get('__page_number'))
        preceding=[p for p in boundaries if page is not None and float(page).is_integer() and p<=page]
        scope_page=max(preceding) if preceding else None
        scope_candidates=boundaries.get(scope_page,[])
        scope_blocks_global=len(boundaries)>1 and scope_page is not None
        if _is_unknown_vendor(original_vendor) and len(scope_candidates)==1:
            assigned_vendor=scope_candidates[0]
            out['見積元']=assigned_vendor
            out['__assigned_vendor_from_pdf']=True
            out['__assigned_vendor_scope_page']=scope_page
        elif _is_unknown_vendor(original_vendor) and not scope_blocks_global and len(final_summary_candidates) == 1:
            assigned_vendor = final_summary_candidates[0]
            out["見積元"] = assigned_vendor
            out["__assigned_vendor_from_pdf"] = True
        elif _is_unknown_vendor(original_vendor) and not scope_blocks_global and len(summary_candidates) == 1:
            assigned_vendor = summary_candidates[0]
            out["見積元"] = assigned_vendor
            out["__assigned_vendor_from_pdf"] = True
        elif _is_unknown_vendor(original_vendor) and not scope_blocks_global and len(candidates) == 1:
            assigned_vendor = candidates[0]
            out["見積元"] = assigned_vendor
            out["__assigned_vendor_from_pdf"] = True
        reassigned.append(out)
        debug_rows.append({
            "source_pdf名": source_pdf,
            "original_company_name": original_vendor,
            "company_name": assigned_vendor,
            "assigned_from_same_pdf": assigned_vendor != original_vendor,
            "抽出元テキスト範囲": _record_text_range(out),
        })

    return _assign_unique_source_heading(reassigned,summary_sources or []), debug_rows


def _detail_vendor_totals(detail_df: pd.DataFrame) -> Dict[Tuple[str, str], int]:
    if detail_df is None or detail_df.empty:
        return {}
    source = detail_df.copy()
    if "元ファイル" not in source.columns:
        source["元ファイル"] = ""
    totals: Dict[Tuple[str, str], int] = {}
    for (_, row) in source.iterrows():
        vendor = normalize_text(row.get("見積元", "")) or "不明"
        source_pdf = source_identity(row.get("元ファイル", ""))
        amount = parse_money(row.get("原価金額")) or 0
        totals[(source_pdf, vendor)] = totals.get((source_pdf, vendor), 0) + int(round(amount))
    return totals


def _detail_items_for_vendor(detail_df: pd.DataFrame, source_pdf: str, vendor: str) -> List[Dict]:
    if detail_df is None or detail_df.empty:
        return []
    source = detail_df.copy()
    if "元ファイル" not in source.columns:
        source["元ファイル"] = ""
    items: List[Dict] = []
    for (_, row) in source.iterrows():
        row_vendor = normalize_text(row.get("見積元", ""))
        row_pdf = source_identity(row.get("元ファイル", ""))
        if row_vendor != vendor:
            continue
        if source_pdf and row_pdf and row_pdf != source_pdf:
            continue
        amount = int(round(parse_money(row.get("原価金額")) or 0))
        items.append({
            "工事項目": normalize_text(row.get("品名", "")),
            "仕様": "",
            "数量": row.get("数量", 1),
            "単位": normalize_text(row.get("単位", "式")) or "式",
            "単価": int(round(parse_money(row.get("原価単価")) or amount)),
            "金額": amount,
            "備考": normalize_text(row.get("備考", "")),
        })
    return items


def _dedupe_vendor_summaries(candidates: List[Dict], detail_totals: Dict[Tuple[str, str], int]) -> List[Dict]:
    """同一PDF・同一業者から複数のまとめが出た場合の二重計上を防ぐ。

    FAX送付案内などの表紙ページと見積本体ページが両方「まとめ」として拾われると、
    同じ工事が2件分として集計されてしまう（例: 表紙のNET金額180,000 + 本体の167,000）。
    ここで実体のある1件に絞り込む。

    判定順:
      1. 明細合計と小計が一致する候補が1件だけ → それを採用（本体ページ）
      2. 候補の小計の合計が明細合計と一致 → 全件採用（本当に別々の工事）
      3. それ以外 → 工事項目が最も多い候補を採用（同数なら小計が大きい方）
    """
    grouped: Dict[Tuple[str, str], List[Dict]] = {}
    order: List[Tuple[str, str]] = []
    for candidate in candidates:
        key = (source_identity(candidate.get("元ファイル", "")), normalize_text(candidate.get("見積元", "")))
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(candidate)

    kept: List[Dict] = []
    for key in order:
        group = grouped[key]
        if len(group) == 1:
            kept.extend(group)
            continue

        detail_total = int(round(detail_totals.get(key, 0) or 0))
        subtotals = [int(round(c.get("改小計") or c.get("小計") or 0)) for c in group]

        exact = [c for c, s in zip(group, subtotals) if detail_total and s == detail_total]
        work_names = {normalize_text(c.get("工事名称", "")) for c in group}
        work_names.discard("")
        if len(exact) == 1:
            chosen = exact
        elif detail_total and sum(subtotals) == detail_total:
            chosen = group
        elif len(work_names) == len(group) and len(work_names) > 1:
            # 工事名がすべて異なる = 同じPDF内の別々の工事とみなして全件残す。
            chosen = group
        else:
            best = max(group, key=lambda c: (len(c.get("工事項目") or []), int(round(c.get("改小計") or c.get("小計") or 0))))
            chosen = [best]

        for c in chosen:
            c["集計根拠"] = f"{c.get('集計根拠', 'summary')}/dedup" if len(chosen) < len(group) else c.get("集計根拠", "summary")
        kept.extend(chosen)
    return kept


def _prefer_final_summaries_per_pdf(candidates: List[Dict]) -> List[Dict]:
    """PDF全体の最終合計がある場合、内訳ページの部分小計を別見積として扱わない。"""
    grouped: Dict[str, List[Dict]] = {}
    order: List[str] = []
    without_source: List[Dict] = []
    for candidate in candidates:
        source_pdf = source_identity(candidate.get("元ファイル", ""))
        if not source_pdf:
            without_source.append(candidate)
            continue
        if source_pdf not in grouped:
            grouped[source_pdf] = []
            order.append(source_pdf)
        grouped[source_pdf].append(candidate)

    kept = list(without_source)
    for source_pdf in order:
        group = grouped[source_pdf]
        final_candidates = [candidate for candidate in group if candidate.get("__has_final_total_evidence")]
        chosen = final_candidates or group
        if final_candidates and len(final_candidates) < len(group):
            for candidate in chosen:
                candidate["集計根拠"] = f"{candidate.get('集計根拠', 'summary')}/pdf_final"
        kept.extend(chosen)
    return kept


def build_cost_basis_dataframe(summary_data: Dict, detail_df: pd.DataFrame, tax_rate: float = 0.10) -> Tuple[pd.DataFrame, List[Dict]]:
    """集計対象を業者ごとの最終税抜小計だけに限定した原価DFを作る。"""
    summary_data = summary_data or {}
    summary_sources = summary_data.get("summary_sources", []) or []
    detail_totals = _detail_vendor_totals(detail_df)
    represented_keys = set()
    represented_pdfs = set()
    vendor_summaries: List[Dict] = []
    summary_candidates: List[Dict] = []

    for source in summary_sources:
        if not isinstance(source, dict):
            continue
        source_pdf = source_identity(source.get("元ファイル", ""))
        page_role = normalize_text(source.get("ページ種別", ""))
        # 内訳ページ末尾の「内訳合計」はPDF全体の見積小計ではない。
        # 表紙・まとめページがないPDFだけ、後段の明細合計フォールバックで扱う。
        if page_role == "detail_page":
            continue
        vendor = normalize_text(source.get("見積元", "")) or "不明"
        if _is_unknown_vendor(vendor):
            candidates = [key_vendor for (key_pdf, key_vendor) in detail_totals if key_pdf == source_pdf and not _is_unknown_vendor(key_vendor)]
            if len(set(candidates)) == 1:
                vendor = candidates[0]
        items = [dict(item) for item in source.get("工事項目", []) if isinstance(item, dict)]
        item_sum = int(round(sum(parse_money(item.get("金額")) or 0 for item in items)))
        subtotal = source.get("改小計")
        if subtotal is None:
            subtotal = source.get("小計")
        if subtotal is None:
            subtotal = item_sum
        if subtotal is None or int(round(subtotal or 0)) == 0:
            subtotal = detail_totals.get((source_pdf, vendor), 0)
        subtotal = int(round(subtotal or 0))
        if subtotal == 0 and not items:
            continue
        rounding = int(round(source.get("端数調整") or 0))
        tax = int(round(source.get("消費税") if source.get("消費税") is not None else subtotal * tax_rate))
        total = int(round(source.get("工事費計") if source.get("工事費計") is not None else subtotal + tax))
        explicit_tax = source.get("消費税") is not None
        explicit_total = source.get("工事費計") is not None
        explicit_rounding = source.get("端数調整") is not None
        has_final_total_evidence = (
            page_role == "cover_summary_page"
            or explicit_tax
            or explicit_rounding
            or (explicit_total and total != subtotal)
        )
        if not items:
            items = _detail_items_for_vendor(detail_df, source_pdf, vendor)
        summary_candidates.append({
            "見積元": vendor,
            "元ファイル": source_pdf,
            "工事名称": normalize_text(source.get("工事名称", "")),
            "工事項目": items,
            "小計": subtotal,
            "端数調整": rounding,
            "改小計": subtotal,
            "消費税": tax,
            "工事費計": total,
            "明細合計": detail_totals.get((source_pdf, vendor), 0),
            "集計根拠": "summary",
            "__has_final_total_evidence": has_final_total_evidence,
        })

    # 表紙ページと見積本体ページが二重に拾われた場合をここで1件に整理する。
    final_summary_candidates = _prefer_final_summaries_per_pdf(summary_candidates)
    for summary in _dedupe_vendor_summaries(final_summary_candidates, detail_totals):
        vendor_summaries.append(summary)
        represented_pdf = source_identity(summary.get("元ファイル", ""))
        represented_keys.add((represented_pdf, normalize_text(summary.get("見積元", ""))))
        if represented_pdf:
            represented_pdfs.add(represented_pdf)

    for (source_pdf, vendor), detail_total in detail_totals.items():
        if (source_pdf, vendor) in represented_keys:
            continue
        # 同一PDFに最終小計がある場合、会社名を誤読した内訳や「不明」の明細合計を
        # 別の業者見積として追加しない。
        if source_pdf and source_pdf in represented_pdfs:
            continue
        if detail_total == 0:
            continue
        items = _detail_items_for_vendor(detail_df, source_pdf, vendor)
        tax = int(round(detail_total * tax_rate))
        vendor_summaries.append({
            "見積元": vendor,
            "元ファイル": source_pdf,
            "工事名称": "",
            "工事項目": items,
            "小計": detail_total,
            "端数調整": 0,
            "改小計": detail_total,
            "消費税": tax,
            "工事費計": detail_total + tax,
            "明細合計": detail_total,
            "集計根拠": "detail_fallback",
        })

    rows: List[Dict] = []
    for idx, summary in enumerate(vendor_summaries, start=1):
        vendor = normalize_text(summary.get("見積元", "")) or "不明"
        subtotal = int(round(summary.get("改小計") or summary.get("小計") or 0))
        rows.append({
            "No": idx,
            "見積元": vendor,
            "品名": f"{vendor} まとめ",
            "数量": 1,
            "単位": "式",
            "原価単価": subtotal,
            "原価金額": subtotal,
            "上乗せ額": 0,
            "見積単価": subtotal,
            "見積金額": subtotal,
            "備考": "集計対象: 業者見積の税抜小計",
        })

    df = pd.DataFrame(rows, columns=OUTPUT_COLUMNS)
    for col in ["数量", "原価単価", "原価金額", "上乗せ額", "見積単価", "見積金額"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    # Retain the real quantity/price grid for callers of the legacy summary-only
    # profit API. An invented quantity-1 summary can otherwise receive a 5,000
    # yen profit that its actual quantity-2 lump line cannot represent.
    if detail_df is not None and not detail_df.empty:
        df.attrs['_markup_details'] = detail_df.to_dict('records')
    return df, vendor_summaries


def summary_data_from_cost_dataframe(summary_data: Dict, cost_df: pd.DataFrame) -> Dict:
    out = dict(summary_data or {})
    items: List[Dict] = []
    if cost_df is not None and not cost_df.empty:
        for (_, row) in cost_df.iterrows():
            amount = int(round(parse_money(row.get("見積金額")) or parse_money(row.get("原価金額")) or 0))
            items.append({
                "見積元": normalize_text(row.get("見積元", "")),
                "工事項目": normalize_text(row.get("品名", "")),
                "仕様": "",
                "数量": row.get("数量", 1),
                "単位": normalize_text(row.get("単位", "式")) or "式",
                "単価": amount,
                "金額": amount,
                "備考": normalize_text(row.get("備考", "")),
            })
    out["工事項目"] = items
    out["小計"] = int(round(sum(parse_money(item.get("金額")) or 0 for item in items)))
    out["端数調整"] = 0
    out["改小計"] = out["小計"]
    out["消費税"] = int(round(out["改小計"] * 0.10))
    out["工事費計"] = out["改小計"] + out["消費税"]
    return out


def _amount_series(df: pd.DataFrame) -> pd.Series:
    if "見積金額" in df.columns:
        return pd.to_numeric(df["見積金額"], errors="coerce").fillna(0)
    if "原価金額" in df.columns:
        return pd.to_numeric(df["原価金額"], errors="coerce").fillna(0)
    if "金額" in df.columns:
        return pd.to_numeric(df["金額"], errors="coerce").fillna(0)
    return pd.Series(dtype=float)


def _build_summary_items_and_totals(summary_data: Dict, detail_df: pd.DataFrame, tax_rate: float = 0.10) -> Tuple[List[Dict], Dict[str, int]]:
    summary_data = summary_data or {}
    items = [dict(item) for item in summary_data.get("工事項目", []) if isinstance(item, dict)]
    detail_total = int(round(_amount_series(detail_df).sum())) if detail_df is not None and not detail_df.empty else 0

    if not items and detail_total:
        items = [{"工事項目": "工事一式", "仕様": "", "数量": 1, "単位": "式", "単価": detail_total, "金額": detail_total, "備考": "明細合計から作成"}]

    original_main_total = sum(
        int(parse_money(item.get("金額")) or 0)
        for item in items
        if not any(keyword in normalize_text(item.get("工事項目")) for keyword in EXPENSE_KEYWORDS)
    )
    profit_changed = bool(detail_df is not None and "上乗せ額" in detail_df.columns and pd.to_numeric(detail_df["上乗せ額"], errors="coerce").fillna(0).sum() != 0)

    if items and detail_total and (profit_changed or original_main_total == detail_total):
        main_indexes = [
            idx for idx, item in enumerate(items)
            if not any(keyword in normalize_text(item.get("工事項目")) for keyword in EXPENSE_KEYWORDS)
        ]
        if main_indexes:
            target_idx = main_indexes[0]
            original_target = int(parse_money(items[target_idx].get("金額")) or 0)
            delta = detail_total - (original_main_total or original_target)
            new_amount = original_target + delta
            items[target_idx]["単価"] = new_amount
            items[target_idx]["金額"] = new_amount

    subtotal = int(round(sum(parse_money(item.get("金額")) or 0 for item in items)))
    rounding = int(round(summary_data.get("端数調整") or 0))
    if not profit_changed and summary_data.get("小計") is not None:
        subtotal = int(round(summary_data.get("小計") or subtotal))
    revised_subtotal = subtotal + rounding
    if not profit_changed and summary_data.get("改小計") is not None:
        revised_subtotal = int(round(summary_data.get("改小計") or revised_subtotal))
    tax = int(round(revised_subtotal * tax_rate))
    if not profit_changed and summary_data.get("消費税") is not None:
        tax = int(round(summary_data.get("消費税") or tax))
    total = revised_subtotal + tax
    if not profit_changed and summary_data.get("工事費計") is not None:
        total = int(round(summary_data.get("工事費計") or total))

    return items, {
        "小計": subtotal,
        "端数調整": rounding,
        "改小計": revised_subtotal,
        "消費税": tax,
        "工事費計": total,
    }


def build_quote_summary_dataframe(summary_data: Dict, detail_df: pd.DataFrame, tax_rate: float = 0.10) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """見積表紙シート。総合金額を確認するための先頭シート。"""
    summary_data = summary_data or {}
    items, totals = _build_summary_items_and_totals(summary_data, detail_df, tax_rate)
    subtotal = totals["小計"]
    rounding = totals["端数調整"]
    revised_subtotal = totals["改小計"]
    tax = totals["消費税"]
    total = totals["工事費計"]

    rows = [
        ["", "彩架建設 見積書", "", "", "", "", "", ""],
        ["", "宛名", summary_data.get("宛名", ""), "", "", "", "", ""],
        ["", "工事名称", summary_data.get("工事名称", ""), "", "", "", "", ""],
        ["", "工事場所", summary_data.get("工事場所", ""), "", "", "", "", ""],
        ["", "支払条件", summary_data.get("支払条件", ""), "", "", "", "", ""],
        ["", "有効期限", summary_data.get("有効期限", ""), "", "", "", "", ""],
        ["", "見積担当", summary_data.get("見積担当", ""), "", "", "", "", ""],
        ["", "会社情報", "彩架建設", "", "", "", "", ""],
        ["", "工事内容まとめ", "", "", "", "", "", ""],
        ["", "", "", "", "", "", "", ""],
        QUOTE_SUMMARY_COLUMNS,
    ]
    for idx, item in enumerate(items, start=1):
        amount = int(round(parse_money(item.get("金額")) or 0))
        rows.append([
            idx,
            item.get("工事項目", ""),
            item.get("仕様", ""),
            item.get("数量", 1),
            item.get("単位", "式"),
            amount,
            amount,
            item.get("備考", ""),
        ])
    rows.extend([
        ["", "", "", "", "", "", "", ""],
        ["", "小計", "", "", "", "", subtotal, ""],
        ["", "端数調整", "", "", "", "", rounding, ""],
        ["", "改小計", "", "", "", "", revised_subtotal, ""],
        ["", "消費税", "", "", "", "", tax, ""],
        ["", "合計金額", "", "", "", "", total, ""],
    ])
    return pd.DataFrame(rows), totals


def _work_summary_fallback_items(detail_df: pd.DataFrame) -> List[Dict]:
    if detail_df is None or detail_df.empty:
        return []
    source = output_dataframe(detail_df)
    group_col = "見積元" if "見積元" in source.columns else None
    if not group_col:
        total = int(round(_amount_series(source).sum()))
        return [{"工事項目": "工事一式", "数量": 1, "単位": "式", "単価": total, "金額": total, "備考": "明細合計から作成"}]

    items: List[Dict] = []
    for company, group in source.groupby(group_col, sort=False):
        company_name = normalize_text(company) or "不明な会社"
        total = int(round(pd.to_numeric(group["見積金額"], errors="coerce").fillna(0).sum()))
        items.append({
            "見積元": company_name,
            "工事項目": f"{company_name} 工事一式",
            "仕様": "",
            "数量": 1,
            "単位": "式",
            "単価": total,
            "金額": total,
            "備考": "明細合計から作成",
        })
    return items


def build_work_summary_dataframe(summary_data: Dict, detail_df: pd.DataFrame, tax_rate: float = 0.10) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """工事別まとめシート。各社のまとめページと明細ページを混ぜず、貼り付け用8列に整える。"""
    summary_data = summary_data or {}
    items, totals = _build_summary_items_and_totals(summary_data, detail_df, tax_rate)
    if not items:
        items = _work_summary_fallback_items(detail_df)
        fallback_total = int(round(sum(parse_money(item.get("金額")) or 0 for item in items)))
        totals = {
            "小計": fallback_total,
            "端数調整": 0,
            "改小計": fallback_total,
            "消費税": int(round(fallback_total * tax_rate)),
            "工事費計": fallback_total + int(round(fallback_total * tax_rate)),
        }

    rows: List[Dict] = []
    for idx, item in enumerate(items, start=1):
        vendor = normalize_text(item.get("見積元", ""))
        note = normalize_text(item.get("備考", ""))
        if vendor and vendor not in note:
            note = f"{vendor} / {note}".strip(" /")
        amount = int(round(parse_money(item.get("金額")) or 0))
        rows.append({
            "No": idx,
            "工事品目": item.get("工事項目", ""),
            "仕様": item.get("仕様", ""),
            "数量": item.get("数量", 1),
            "単位": item.get("単位", "式"),
            "単価": amount,
            "金額": amount,
            "備考": note,
        })

    total_rows = [
        ("小計", totals["小計"]),
        ("端数調整", totals["端数調整"]),
        ("改小計", totals["改小計"]),
        ("消費税", totals["消費税"]),
        ("合計金額", totals["工事費計"]),
    ]
    for label, amount in total_rows:
        rows.append({
            "No": "",
            "工事品目": label,
            "仕様": "",
            "数量": "",
            "単位": "",
            "単価": "",
            "金額": amount,
            "備考": "",
        })

    return pd.DataFrame(rows, columns=NUMBERS_OUTPUT_COLUMNS), totals


def build_vendor_work_summary_dataframe(vendor_summaries: List[Dict], cost_df: pd.DataFrame, tax_rate: float = 0.10) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """業者ごとのまとめだけを2枚目に出す。明細合計は集計に使わない。"""
    cost_amount_by_vendor: Dict[str, int] = {}
    if cost_df is not None and not cost_df.empty:
        for vendor, group in cost_df.groupby("見積元", sort=False):
            cost_amount_by_vendor[normalize_text(vendor)] = int(round(pd.to_numeric(group["見積金額"], errors="coerce").fillna(0).sum()))

    # 同じ業者のまとめが複数ある場合、業者合計を各まとめへ按分する。
    # （全まとめに満額を割り当てると、業者合計が件数ぶん倍増してしまう）
    vendor_occurrences: Dict[str, int] = {}
    for summary in vendor_summaries or []:
        v = normalize_text(summary.get("見積元", "")) or "不明"
        vendor_occurrences[v] = vendor_occurrences.get(v, 0) + 1
    vendor_remaining = dict(cost_amount_by_vendor)
    vendor_seen: Dict[str, int] = {}

    rows: List[Dict] = []
    subtotal_total = 0
    for summary in vendor_summaries or []:
        vendor = normalize_text(summary.get("見積元", "")) or "不明"
        own_subtotal = int(round(summary.get("改小計") or summary.get("小計") or 0))
        if vendor in cost_amount_by_vendor:
            vendor_seen[vendor] = vendor_seen.get(vendor, 0) + 1
            if vendor_seen[vendor] >= vendor_occurrences.get(vendor, 1):
                # 最後の1件で残額を渡し切り、合計が必ず一致するようにする。
                subtotal = int(round(vendor_remaining.get(vendor, 0)))
            else:
                share = int(round(cost_amount_by_vendor[vendor] / max(vendor_occurrences.get(vendor, 1), 1)))
                subtotal = min(share, int(round(vendor_remaining.get(vendor, 0))))
            vendor_remaining[vendor] = int(round(vendor_remaining.get(vendor, 0))) - subtotal
        else:
            subtotal = own_subtotal
        subtotal_total += subtotal
        tax = int(round(subtotal * tax_rate))
        total = subtotal + tax
        rows.append({"No": "", "工事品目": f"【{vendor} まとめ】", "仕様": source_identity(summary.get("元ファイル", "")), "数量": "", "単位": "", "単価": "", "金額": "", "備考": summary.get("集計根拠", "")})
        items = [dict(item) for item in summary.get("工事項目", []) if isinstance(item, dict)]
        if not items:
            items = [{"工事項目": f"{vendor} 工事一式", "仕様": "", "数量": 1, "単位": "式", "単価": subtotal, "金額": subtotal, "備考": ""}]
        for item_idx, item in enumerate(items, start=1):
            amount = int(round(parse_money(item.get("金額")) or 0))
            rows.append({
                "No": item_idx,
                "工事品目": normalize_text(item.get("工事項目", "")),
                "仕様": normalize_text(item.get("仕様", "")),
                "数量": item.get("数量", 1),
                "単位": normalize_text(item.get("単位", "式")) or "式",
                "単価": int(round(parse_money(item.get("単価")) or amount)),
                "金額": amount,
                "備考": normalize_text(item.get("備考", "")),
            })
        rows.extend([
            {"No": "", "工事品目": f"{vendor} 小計", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": subtotal, "備考": "集計対象"},
            {"No": "", "工事品目": f"{vendor} 消費税", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": tax, "備考": ""},
            {"No": "", "工事品目": f"{vendor} 合計", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": total, "備考": ""},
            {"No": "", "工事品目": "", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": "", "備考": ""},
        ])

    total_tax = int(round(subtotal_total * tax_rate))
    totals = {
        "小計": subtotal_total,
        "端数調整": 0,
        "改小計": subtotal_total,
        "消費税": total_tax,
        "工事費計": subtotal_total + total_tax,
    }
    rows.extend([
        {"No": "", "工事品目": "全業者 小計", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": totals["小計"], "備考": ""},
        {"No": "", "工事品目": "全業者 消費税", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": totals["消費税"], "備考": ""},
        {"No": "", "工事品目": "全業者 合計", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": totals["工事費計"], "備考": ""},
    ])
    return pd.DataFrame(rows, columns=NUMBERS_OUTPUT_COLUMNS), totals


def vendor_detail_dataframe(detail_df: pd.DataFrame) -> Tuple[pd.DataFrame, List[Dict[str, str]]]:
    """3枚目は業者ごとの確認用明細。ここは原価合計には使わない。"""
    if detail_df is None or detail_df.empty:
        return pd.DataFrame(columns=NUMBERS_OUTPUT_COLUMNS), []
    source = detail_df.copy()
    rows: List[Dict] = []
    for vendor, group in source.groupby("見積元", sort=False):
        vendor_name = normalize_text(vendor) or "不明"
        rows.append({"No": "", "工事品目": f"【{vendor_name} 明細】", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": "", "備考": "確認用・集計対象外"})
        for item_idx, (_, row) in enumerate(group.iterrows(), start=1):
            rows.append({
                "No": item_idx,
                "工事品目": row.get("品名", ""),
                "仕様": row.get("仕様", ""),
                "数量": row.get("数量", ""),
                "単位": row.get("単位", ""),
                "単価": row.get("見積単価", row.get("原価単価", "")),
                "金額": row.get("見積金額", row.get("原価金額", "")),
                "備考": row.get("備考", ""),
            })
        detail_total = int(round(pd.to_numeric(group.get("見積金額", group["原価金額"]), errors="coerce").fillna(0).sum()))
        rows.append({"No": "", "工事品目": f"{vendor_name} 明細合計", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": detail_total, "備考": "確認用"})
        rows.append({"No": "", "工事品目": "", "仕様": "", "数量": "", "単位": "", "単価": "", "金額": "", "備考": ""})
    return pd.DataFrame(rows, columns=NUMBERS_OUTPUT_COLUMNS), []


def _is_summary_name(name: str) -> bool:
    return any(keyword in name for keyword in SUMMARY_KEYWORDS)


def build_intermediate_dataframe(records: List[Dict]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """AI/PDF parser outputを安全な中間明細に正規化する。"""
    rows = []
    totals = {"小計": 0, "消費税": 0, "税込合計": 0}

    for idx, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            continue

        name = normalize_text(_first_present(record, ["品名", "項目名", "工事品目", "名称・内容", "名称", "商品名・工事名"]))
        spec = normalize_text(_first_present(record, ["仕様", "規格", "摘要", "内容"]))

        amount = parse_money(_first_present(record, ["原価金額", "金額", "amount"]))
        unit_price = parse_money(_first_present(record, ["原価単価", "単価", "unit_price"]))
        quantity, unit = split_quantity_unit(
            _first_present(record, ["数量", "quantity"]),
            _first_present(record, ["単位", "unit"]),
        )

        declared_subtotal = parse_money(_first_present(record, ["PDF小計", "見積税抜合計", "小計", "税抜合計"]))
        declared_tax = parse_money(_first_present(record, ["消費税", "税額"]))
        declared_total = parse_money(_first_present(record, ["税込合計", "合計", "総合計"]))
        if declared_subtotal:
            totals["小計"] = int(round(declared_subtotal))
        if declared_tax:
            totals["消費税"] = int(round(declared_tax))
        if declared_total:
            totals["税込合計"] = int(round(declared_total))

        if name and _is_summary_name(name):
            continue

        note_parts = [normalize_text(record.get("備考", ""))] if normalize_text(record.get("備考", "")) else []
        if not name:
            note_parts.append("品名要確認")
        if quantity is None:
            note_parts.append("数量要確認")
        if not unit:
            note_parts.append("単位要確認")
        if unit_price is None:
            note_parts.append("単価要確認")
        if amount is None:
            note_parts.append("金額要確認")

        if quantity not in (None, 0) and unit_price is not None and amount is not None:
            expected = line_amount(quantity, unit_price)
            actual = int(round(amount))
            if expected != actual:
                note_parts.append(f"単価×数量={expected:,}円")

        rows.append(
            {
                "No": _first_present(record, ["No", "No.", "番号"], idx) or idx,
                "見積元": normalize_text(_first_present(record, ["見積元", "会社名", "vendor"], "不明")),
                "品名": name,
                "仕様": spec,
                "工事種別": normalize_text(record.get("工事種別", "")),
                "部位": normalize_text(record.get("部位", "")),
                "抽出元テキスト範囲": normalize_text(record.get("抽出元テキスト範囲", "")),
                "数量": quantity if quantity is not None else pd.NA,
                "単位": unit,
                "原価単価": unit_price if unit_price is not None else pd.NA,
                "原価金額": amount if amount is not None else pd.NA,
                "上乗せ額": 0,
                "見積単価": unit_price if unit_price is not None else pd.NA,
                "見積金額": amount if amount is not None else pd.NA,
                "備考": " / ".join(note_parts),
                "原本備考": normalize_text(record.get("備考", "")),
                "自動補足後の備考": " / ".join(note_parts),
                "元ファイル": source_identity(record.get("__source_name", "")),
                "ページ": record.get("__page_number", ""),
            }
        )

    df = pd.DataFrame(rows, columns=OUTPUT_COLUMNS + ["仕様", "工事種別", "部位", "抽出元テキスト範囲", "元ファイル", "ページ", "原本備考", "自動補足後の備考"])
    for col in ["数量", "原価単価", "原価金額", "上乗せ額", "見積単価", "見積金額"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df, totals


def validate_intermediate(df: pd.DataFrame, totals: Optional[Dict[str, int]] = None) -> List[Dict[str, str]]:
    issues: List[Dict[str, str]] = []
    totals = totals or {}

    required = ["品名", "数量", "単位", "原価単価", "原価金額"]
    for idx, row in df.iterrows():
        missing = []
        for col in required:
            value = row.get(col)
            if pd.isna(value) or normalize_text(value) == "":
                missing.append(col)
        if missing:
            issues.append({"レベル": "停止", "内容": f"No {row.get('No', idx + 1)}: {', '.join(missing)} が未取得です。"})

        if pd.notna(row.get("数量")) and _safe_float(row.get("数量")) <= 0:
            issues.append({"レベル": "停止", "内容": f"No {row.get('No', idx + 1)}: 数量は正の値で指定してください。"})

        qty = row.get("数量")
        price = row.get("原価単価")
        amount = row.get("原価金額")
        if pd.notna(qty) and pd.notna(price) and pd.notna(amount):
            expected = line_amount(qty, price)
            actual = int(round(float(amount)))
            if expected != actual:
                issues.append({"レベル": "停止", "内容": f"No {row.get('No', idx + 1)}: 単価×数量({expected:,}円)と原価金額({actual:,}円)が一致しません。"})

    subtotal = int(round(pd.to_numeric(df["原価金額"], errors="coerce").fillna(0).sum())) if not df.empty else 0
    pdf_subtotal = int(totals.get("小計") or 0)
    pdf_tax = int(totals.get("消費税") or 0)
    pdf_total = int(totals.get("税込合計") or 0)

    if pdf_subtotal and subtotal != pdf_subtotal:
        issues.append({"レベル": "停止", "内容": "PDFの小計と抽出明細の合計が一致していません。明細の読み取りにズレがある可能性があります。出力前に確認してください。"})
    if pdf_subtotal and pdf_tax and pdf_total and pdf_subtotal + pdf_tax != pdf_total:
        issues.append({"レベル": "停止", "内容": f"PDF小計+消費税({pdf_subtotal + pdf_tax:,}円)と税込合計({pdf_total:,}円)が一致しません。"})

    return issues


def apply_profit(df: pd.DataFrame, profit_mode: str, profit_val: float = 0, company_profits: Optional[Dict[str, float]] = None, detail_df: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """固定・率指定も明細で配分し、会社別集計の丸めによる上乗せ増減を防ぐ。"""
    if detail_df is None and df.attrs.get('_markup_details'):
        candidate = pd.DataFrame(df.attrs['_markup_details'])
        summary_cost = df.groupby('見積元',sort=False)['原価金額'].sum().to_dict()
        detail_cost = candidate.groupby('見積元',sort=False)['原価金額'].sum().to_dict()
        if summary_cost == detail_cost:
            detail_df = candidate
    if profit_mode == "見積元（会社）ごとに金額を指定する":
        return apply_company_profit_to_details(detail_df if detail_df is not None else df, df, company_profits)[1][OUTPUT_COLUMNS]
    detail = detail_df if detail_df is not None else df
    base = int(round(pd.to_numeric(detail["原価金額"], errors="coerce").fillna(0).sum()))
    add = 0
    if profit_mode == "固定金額（円）を全体に割り振る":
        add = int(round(float(profit_val or 0)))
    elif profit_mode == "パーセンテージ（%）で全体に乗せる":
        positive = pd.to_numeric(detail["原価金額"], errors="coerce").clip(lower=0).sum()
        add = int(round(positive * float(profit_val or 0) / 100))
    allocated = _allocate_group_markup(detail, base + add)
    profits = allocated.groupby("見積元", sort=False)["上乗せ額"].sum().to_dict()
    return apply_company_profit_to_details(detail, df, profits)[1][OUTPUT_COLUMNS]


def _unit_price_factor(unit_price: float) -> float:
    if unit_price >= 50000:
        return 1.5
    if unit_price >= 10000:
        return 1.2
    if unit_price >= 3000:
        return 1.0
    if unit_price < 500:
        return 0.1
    if unit_price < 1000:
        return 0.3
    return 0.6


def _item_class_factor(name: str) -> float:
    text = normalize_text(name)
    if any(keyword in text for keyword in EXPENSE_MARKUP_KEYWORDS):
        return 0.2
    if any(keyword in text for keyword in LIGHT_WORK_KEYWORDS):
        return 0.6
    if any(keyword in text for keyword in PREFERRED_MARKUP_KEYWORDS):
        return 1.5
    if any(keyword in text for keyword in MATERIAL_KEYWORDS):
        return 1.0
    return 1.0


def _markup_unit_cap(unit_price: float) -> Optional[float]:
    if unit_price <= 0:
        return None
    if unit_price < 500:
        return unit_price * 1.2
    if unit_price < 1000:
        return unit_price * 2.0
    if unit_price < 3000:
        return unit_price * 3.0
    return None


def _safe_float(value, default: float = 0.0) -> float:
    """NaN / 欠損 / 数値でない値を安全な既定値に落とす。

    数量や金額が未取得の明細（pd.NA）がそのまま計算に入ると、
    `NaN or 1` が NaN のままになり int(math.ceil(NaN)) で ValueError になる。
    """
    if value is None or value is pd.NA:
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(num) or math.isinf(num):
        return default
    return num


def _round_unit_naturally(value: float) -> int:
    value = _safe_float(value, 0.0)
    if value <= 0:
        return 0
    unit = 1000 if value >= 50000 else 100
    return int(math.ceil(value / unit) * unit)


def _best_adjustment_index(group: pd.DataFrame) -> Optional[int]:
    candidates = []
    for idx, row in group.iterrows():
        name = normalize_text(row.get("品名", ""))
        unit_price = _safe_float(row.get("原価単価"), 0.0)
        amount = _safe_float(row.get("原価金額"), 0.0)
        if any(keyword in name for keyword in EXPENSE_MARKUP_KEYWORDS):
            continue
        candidates.append((unit_price, amount, idx))
    if not candidates:
        for idx, row in group.iterrows():
            candidates.append((_safe_float(row.get("原価単価"), 0.0), _safe_float(row.get("原価金額"), 0.0), idx))
    if not candidates:
        return None
    return sorted(candidates, reverse=True)[0][2]


def _balanced_natural_allocation(desired, caps, quanta, target):
    """Choose exact, readable prices closest to the cost-weighted targets."""
    indices = list(desired)
    for width in (1, 2, 3, 5, 8):
        states = {0: (0.0, ())}
        for position, idx in enumerate(indices):
            quantum = quanta[idx]
            centre = round(desired[idx] / quantum)
            choices = [n * quantum for n in range(max(0, centre - width), centre + width + 1)
                       if n * quantum <= caps[idx]]
            if not choices:
                states = {}
                break
            scale = max(quantum, desired[idx] * .3, 1000)
            next_states = {}
            for running, (penalty, prior) in states.items():
                for amount in choices:
                    subtotal = running + amount
                    if subtotal > target:
                        continue
                    score = penalty + ((amount - desired[idx]) / scale) ** 2
                    earlier = next_states.get(subtotal)
                    if earlier is None or score < earlier[0]:
                        next_states[subtotal] = (score, prior + (amount,))
            if len(next_states) > 30000:
                remaining = sum(desired[i] for i in indices[position + 1:])
                scale = max(remaining * .25, 1000)
                best = sorted(next_states, key=lambda total: next_states[total][0]
                              + ((target - total - remaining) / scale) ** 2)[:30000]
                next_states = {total: next_states[total] for total in best}
            states = next_states
            if not states:
                break
        if target in states:
            return dict(zip(indices, states[target][1]))
    return None


def _integer_quote_rates(detail, proposal, target, *, pool_similar, allow_low_price_cap_override, balance_multiplier):
    """Rebalance the exact total with whole-yen customer prices, never extra fees."""
    from markup_rules import fixed_price, measured_add_cap, natural_rate_tick
    groups = {}
    fixed = 0
    positive_cost = sum(max(0, float(v)) for v in detail["原価金額"])
    increment = target - sum(float(v) for v in detail["原価金額"])
    ratio = increment / positive_cost if positive_cost else 0
    for idx, row in detail.iterrows():
        qty, rate, amount = map(float, (row["数量"], row["原価単価"], row["原価金額"]))
        lump = normalize_text(row["単位"]) in ("式", "一式")
        if lump or qty <= 0 or rate <= 0 or amount <= 0 or fixed_price(row.get('単価固定', False)):
            quoted = float(proposal.at[idx, "見積単価"])
            line = int(proposal.at[idx, "見積金額"])
            if not quoted.is_integer():
                raise ValueError("一式または固定項目の単価を整数円で確定できません。明細を確認してください。")
            fixed += line
            continue
        name = re.sub(r"\d+階|\s+", "", normalize_text(row["品名"]))
        key = (name, normalize_text(row.get("仕様", "")), row["単位"], rate) if pool_similar else (idx,)
        groups.setdefault(key, []).append((idx, qty, rate))
    group_rows = list(groups.values())
    total = target - fixed
    for quantum, radius in ((100, 4), (10, 10), (1, 18), (1, 50)):
        options, anchors = [], []
        for rows in group_rows:
            original = rows[0][2]
            preferred = sum(float(proposal.at[i, "見積単価"]) * q for i, q, _ in rows) / sum(q for _, q, _ in rows)
            floor = math.ceil(original)
            caps = {}
            for i, qty, _ in rows:
                cost = float(detail.at[i, "原価金額"])
                caps[i] = (math.floor(increment * cost / positive_cost * balance_multiplier)
                           if balance_multiplier is not None and positive_cost
                           else measured_add_cap(cost, ratio, allow_low_price_cap_override))
            center = int(round(preferred / quantum))
            rates = {floor, *(n * quantum for n in range(center - radius, center + radius + 1))}
            choices = {}
            for rate in rates:
                if rate < floor or any(caps[i] is not None and line_amount(q, rate) - float(detail.at[i, "原価金額"]) > caps[i]
                                       for i, q, _ in rows):
                    continue
                amount = sum(line_amount(q, rate) for _, q, _ in rows)
                # Prefer nearby prices and tidy figures, not just the first solution.
                cost = sum(abs(rate - float(proposal.at[i, "見積単価"])) * q for i, q, _ in rows)
                if rate != original and rate % natural_rate_tick(rate):
                    cost += max(1.0, sum(q for _, q, _ in rows)) * 2
                candidate = (cost, rate)
                if amount not in choices or candidate < choices[amount]:
                    choices[amount] = candidate
            if not choices:
                break
            options.append(choices)
            anchors.append(min(choices, key=lambda a: choices[a]))
        if len(options) != len(group_rows):
            continue
        mins = [0] * (len(options) + 1)
        maxs, near = mins.copy(), mins.copy()
        for k in range(len(options) - 1, -1, -1):
            mins[k] = mins[k+1] + min(options[k])
            maxs[k] = maxs[k+1] + max(options[k])
            near[k] = near[k+1] + anchors[k]
        states = {0: (0.0, ())}
        for k, fees in enumerate(options):
            next_states = {}
            for running, (cost, rates) in states.items():
                for amount, (delta, rate) in fees.items():
                    value = running + amount
                    if not mins[k+1] <= total - value <= maxs[k+1]:
                        continue
                    new_cost = cost + delta
                    if value not in next_states or new_cost < next_states[value][0]:
                        next_states[value] = (new_cost, rates + (rate,))
            if len(next_states) > 3000:
                best = sorted(next_states, key=lambda value: (next_states[value][0] + abs(total - value - near[k+1]), value))[:3000]
                next_states = {value: next_states[value] for value in best}
            states = next_states
            if not states:
                break
        if total in states and len(states[total][1]) == len(group_rows):
            output = proposal.copy()
            for rows, rate in zip(group_rows, states[total][1]):
                for idx, qty, _ in rows:
                    amount = line_amount(qty, rate)
                    output.at[idx, "見積単価"] = rate
                    output.at[idx, "見積金額"] = amount
                    output.at[idx, "上乗せ額"] = amount - float(detail.at[idx, "原価金額"])
            return output
    return None


def _allocate_group_markup(detail_df: pd.DataFrame, target_total: int, pool_similar: bool = True,
                           *, allow_low_price_cap_override: bool = False,
                           balance_multiplier: Optional[float] = None) -> pd.DataFrame:
    proposal = _allocate_markup_proposal(detail_df, target_total, pool_similar,
        allow_low_price_cap_override=allow_low_price_cap_override, balance_multiplier=balance_multiplier)
    if all(float(v).is_integer() for v in proposal["見積単価"]):
        return proposal
    for grouped in ((True, False) if pool_similar else (False,)):
        result = _integer_quote_rates(detail_df, proposal, target_total, pool_similar=grouped,
            allow_low_price_cap_override=allow_low_price_cap_override, balance_multiplier=balance_multiplier)
        if result is not None:
            return result
    raise ValueError("整数円の単価では指定額に一致する配分を確定できません。単価や上乗せ額を見直してください。")


def _allocate_markup_proposal(detail_df: pd.DataFrame, target_total: int, pool_similar: bool = True,
                           *, allow_low_price_cap_override: bool = False,
                           balance_multiplier: Optional[float] = None) -> pd.DataFrame:
    from markup_rules import LUMP_MAX_ADD, LUMP_MAX_RATIO, quantity_steps, exact_remainder, natural_rate_tick, measured_add_cap, fixed_price
    if type(allow_low_price_cap_override) is not bool:
        raise ValueError('指定額を優先する設定を確認してください。')
    out = detail_df.copy()
    issues = validate_intermediate(out)
    if issues:
        raise ValueError("読み取り明細を確認してください。" + " / ".join(i["内容"] for i in issues))
    if pool_similar:
        # The same work on different floors should retain the same unit price.
        groups = {}
        for idx, row in out.iterrows():
            if normalize_text(row["単位"]) in ("式", "一式") or float(row["原価金額"]) <= 0 or fixed_price(row.get('単価固定', False)):
                key = (idx,)
            else:
                name = re.sub(r"\d+階", "", normalize_text(row["品名"]))
                key = (re.sub(r"\s+", "", name), normalize_text(row.get("仕様", "")), row["単位"], float(row["原価単価"]))
            groups.setdefault(key, []).append(idx)
        if any(len(indices) > 1 for indices in groups.values()):
            pooled = out.loc[[indices[0] for indices in groups.values()]].copy()
            for indices in groups.values():
                pooled.at[indices[0], "数量"] = out.loc[indices, "数量"].sum()
                pooled.at[indices[0], "原価金額"] = out.loc[indices, "原価金額"].sum()
            try:
                allocated = _allocate_markup_proposal(pooled, target_total, pool_similar=False,
                    allow_low_price_cap_override=allow_low_price_cap_override,
                    balance_multiplier=balance_multiplier)
                for indices in groups.values():
                    rate = allocated.at[indices[0], "見積単価"]
                    for idx in indices:
                        amount = line_amount(out.at[idx, "数量"], rate)
                        out.at[idx, "見積単価"] = rate
                        out.at[idx, "見積金額"] = amount
                        out.at[idx, "上乗せ額"] = amount - out.at[idx, "原価金額"]
                if int(round(out["見積金額"].sum())) == target_total:
                    return out
            except ValueError:
                pass  # Fractional quantities may need individual yen rounding.
    original_total = int(round(pd.to_numeric(out["原価金額"]).sum()))
    increment = int(round(target_total - original_total))
    if increment < 0:
        raise ValueError("原価小計と会社別小計が一致しません。値引き・明細の欠落を確認してください。")
    out["上乗せ額"] = 0.0
    out["見積単価"] = pd.to_numeric(out["原価単価"]).astype(float)
    out["見積金額"] = pd.to_numeric(out["原価金額"]).astype(float)
    if not increment:
        return out
    positive_cost = sum(float(r['原価金額']) for _, r in out.iterrows() if float(r['原価金額']) > 0)
    profit_ratio = increment / positive_cost if positive_cost else 0
    weights, caps, steps, natural_steps = {}, {}, {}, {}
    for idx, row in out.iterrows():
        amount, rate, qty = (float(row[col]) for col in ("原価金額", "原価単価", "数量"))
        if amount <= 0 or rate <= 0 or qty <= 0:
            continue
        if fixed_price(row.get('単価固定', False)):
            continue
        lump = normalize_text(row["単位"]) in ("式", "一式")
        steps[idx], natural_steps[idx] = quantity_steps(qty, lump)
        if not lump:
            from fractions import Fraction
            fraction = Fraction(str(qty)).limit_denominator(1000)
            tick = math.lcm(fraction.denominator, natural_rate_tick(rate))
            natural_steps[idx] = int(fraction * tick)
        if balance_multiplier is not None and positive_cost > 0:
            cap = min(increment, math.floor(increment * amount / positive_cost * balance_multiplier))
        else:
            cap = measured_add_cap(amount, profit_ratio, allow_low_price_cap_override)
            cap = increment if cap is None else cap
            if lump:
                cap = min(cap, int(amount * LUMP_MAX_RATIO), LUMP_MAX_ADD)
        caps[idx] = cap // steps[idx] * steps[idx]
        factor = min(1.2, max(.6, _item_class_factor(row['品名'])))
        weights[idx] = amount * factor
    if sum(caps.values()) < increment:
        rule = ('全体の指定上乗せ額を原価比に応じて配る上限です。' if balance_multiplier is not None
                else '一式は5,000円刻み・原価50％以内・最大5万円です。')
        raise ValueError(f"指定の上乗せ {increment:,}円を、固定単価・配分上限を守って配分できません。{rule}条件を確認してください。")
    desired = dict.fromkeys(weights, 0.0)
    active = {i for i in weights if caps[i] > 0}
    remaining = float(increment)
    while active and remaining > 1e-7:
        total_weight = sum(weights[i] for i in active)
        limited = {i for i in active if remaining * weights[i] / total_weight >= caps[i]}
        if not limited:
            for i in active:
                desired[i] = remaining * weights[i] / total_weight
            break
        for i in limited:
            desired[i] = float(caps[i])
            remaining -= caps[i]
        active -= limited
    balanced = None
    if balance_multiplier is not None:
        balanced = _balanced_natural_allocation(desired, caps, natural_steps, increment)
    if balanced is not None:
        allocations, extra = balanced, {}
    else:
        allocations = {i: int(desired[i] // natural_steps[i]) * natural_steps[i] for i in weights}
        residual = increment - sum(allocations.values())
        preferred = sorted(weights, key=lambda i: (desired[i] - allocations[i]) / natural_steps[i])
        extra = None
        rounding_room = {}
        for i in weights:
            room = natural_steps[i]
            if float(out.at[i, "数量"]) == 1 and normalize_text(out.at[i, "単位"]) not in ("式", "一式"):
                room = max(room, int(min(float(out.at[i, "原価金額"]) * 0.2, 5000)))
            rounding_room[i] = min(caps[i] - allocations[i], room)
        extra = exact_remainder(residual, [(i, natural_steps[i], rounding_room[i]) for i in preferred])
        if extra is None:
            extra = exact_remainder(residual, [(i, steps[i], rounding_room[i]) for i in preferred])
    if extra is None:
        # Rebalance within a bounded rounding neighborhood of the fair allocation.
        # Never reset the fair allocation and solve the entire profit as coins.
        radius = min(10000, max(natural_steps.values()))
        lower = {i: max(0, allocations[i] - max(radius, natural_steps[i])) // steps[i] * steps[i] for i in weights}
        upper = {i: min(caps[i], allocations[i] + max(radius, natural_steps[i])) for i in weights}
        extra = exact_remainder(increment - sum(lower.values()),
            [(i, steps[i], upper[i] - lower[i]) for i in preferred])
        allocations = lower
    if extra is None:
        raise ValueError("指定額を単価×数量と一式5,000円刻みで正確に配分できません。上乗せ額を変更してください。端数を一式へ寄せる処理は行いません。")
    for i in weights:
        add = allocations[i] + extra.get(i, 0)
        qty = float(out.at[i, "数量"])
        rate = round(float(out.at[i, "原価単価"]) + add / qty, 2)
        amount = line_amount(qty, rate)
        out.at[i, "見積単価"] = rate
        out.at[i, "見積金額"] = amount
        out.at[i, "上乗せ額"] = amount - float(out.at[i, "原価金額"])
    if int(round(out["見積金額"].sum())) != target_total:
        raise ValueError("配分後の明細合計と指定額が一致しません。")
    return out


def apply_company_profit_to_details(detail_df: pd.DataFrame, cost_df: pd.DataFrame, company_profits: Optional[Dict[str, float]] = None) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """会社ごとの上乗せ額を明細行へ自然配分し、まとめ小計と明細合計を一致させる。"""
    company_profits = company_profits or {}
    detail_out = detail_df.copy()
    cost_out = cost_df.copy()
    if detail_out.empty or cost_out.empty:
        return detail_out, cost_out
    detail_out["上乗せ額"] = 0
    detail_out["見積単価"] = detail_out["原価単価"]
    detail_out["見積金額"] = detail_out["原価金額"]

    for company, cost_group in cost_out.groupby("見積元", sort=False):
        company_name = normalize_text(company)
        add = int(round(_safe_float(company_profits.get(company_name, 0), 0.0)))
        base_total = int(round(pd.to_numeric(cost_group["原価金額"], errors="coerce").fillna(0).sum()))
        target_total = base_total + add
        mask = detail_out["見積元"].astype(str) == str(company_name)
        if not mask.any():
            raise ValueError(f"{company_name} の明細が見つかりません。")
        detail_base = int(round(pd.to_numeric(detail_out.loc[mask, "原価金額"]).sum()))
        if detail_base != base_total:
            raise ValueError(f"{company_name}: 原価小計 {base_total:,}円と明細合計 {detail_base:,}円が一致しません。明細・値引きを確認してください。")
        allocated = _allocate_group_markup(detail_out.loc[mask], target_total)
        for col in ["上乗せ額", "見積単価", "見積金額"]:
            detail_out.loc[allocated.index, col] = allocated[col]
        actual_total = int(round(pd.to_numeric(allocated["見積金額"], errors="coerce").fillna(0).sum()))
        cost_mask = cost_out["見積元"].astype(str) == str(company_name)
        if cost_mask.any():
            indices = list(cost_out[cost_mask].index)
            idx = indices[0]
            cost_out.at[idx, "上乗せ額"] = actual_total - base_total
            cost_out.at[idx, "見積単価"] = actual_total
            cost_out.at[idx, "見積金額"] = actual_total
            # 先頭行に業者の合計を集約するため、同一業者の残り行は0にして二重計上を防ぐ。
            for extra_idx in indices[1:]:
                cost_out.at[extra_idx, "上乗せ額"] = 0
                cost_out.at[extra_idx, "見積単価"] = 0
                cost_out.at[extra_idx, "見積金額"] = 0
    return detail_out, cost_out


def _copy_table_from_rows(rows: List[Dict], amount_key: str = "見積金額", unit_key: str = "見積単価") -> pd.DataFrame:
    out_rows = []
    for row in rows:
        out_rows.append({
            "工事項目": normalize_text(row.get("品名", row.get("工事項目", ""))),
            "数量": row.get("数量", 1),
            "単位": normalize_text(row.get("単位", "式")) or "式",
            "単価（円）": int(round(parse_money(row.get(unit_key)) or parse_money(row.get("単価")) or parse_money(row.get(amount_key)) or 0)),
            "金額（円）": int(round(parse_money(row.get(amount_key)) or parse_money(row.get("金額")) or 0)),
            "備考": normalize_text(row.get("備考", "")),
        })
    return pd.DataFrame(out_rows, columns=COPY_TABLE_COLUMNS)


def _totals_table(subtotal: int, tax_rate: float = 0.10) -> pd.DataFrame:
    tax = int(round(subtotal * tax_rate))
    return pd.DataFrame([
        {"工事項目": "小計", "数量": subtotal, "単位": "", "単価（円）": "", "金額（円）": "", "備考": ""},
        {"工事項目": "消費税", "数量": tax, "単位": "", "単価（円）": "", "金額（円）": "", "備考": ""},
        {"工事項目": "合計", "数量": subtotal + tax, "単位": "", "単価（円）": "", "金額（円）": "", "備考": ""},
    ], columns=COPY_TABLE_COLUMNS)


def build_vendor_copy_sheets(vendor_summaries: List[Dict], detail_df: pd.DataFrame, cost_df: pd.DataFrame, tax_rate: float = 0.10) -> List[Tuple[str, pd.DataFrame]]:
    """業者ごとに まとめ/明細 の貼り付け用シートを作る。"""
    sheets: List[Tuple[str, pd.DataFrame]] = []
    if cost_df is None or cost_df.empty:
        return sheets
    detail_source = detail_df.copy() if detail_df is not None else pd.DataFrame()
    summary_by_vendor = {normalize_text(s.get("見積元", "")): s for s in vendor_summaries or []}
    used_names: Dict[str, int] = {}

    def sheet_name(base: str) -> str:
        clean = re.sub(r"[:\\\\/?*\\[\\]]", "", base)[:28] or "sheet"
        count = used_names.get(clean, 0)
        used_names[clean] = count + 1
        return clean if count == 0 else f"{clean[:25]}_{count + 1}"

    for vendor, cost_group in cost_df.groupby("見積元", sort=False):
        vendor_name = normalize_text(vendor) or "不明"
        subtotal = int(round(pd.to_numeric(cost_group["見積金額"], errors="coerce").fillna(0).sum()))
        summary = summary_by_vendor.get(vendor_name, {})
        summary_items = []
        if summary.get("集計根拠") != "detail_fallback":
            for item in summary.get("工事項目", []) or []:
                amount = int(round(parse_money(item.get("金額")) or 0))
                if not amount:
                    continue
                ratio = subtotal / max(int(round(summary.get("改小計") or summary.get("小計") or amount)), 1)
                estimate_amount = int(round(amount * ratio))
                qty = parse_money(item.get("数量")) or 1
                summary_items.append({
                    "工事項目": normalize_text(item.get("工事項目", "")),
                    "数量": qty,
                    "単位": normalize_text(item.get("単位", "式")) or "式",
                    "単価": int(round(estimate_amount / (qty or 1))),
                    "金額": estimate_amount,
                    "備考": normalize_text(item.get("備考", "")),
                })
        if not summary_items:
            for _, row in cost_group.iterrows():
                summary_items.append({
                    "工事項目": normalize_text(row.get("品名", f"{vendor_name} 工事一式")),
                    "数量": row.get("数量", 1),
                    "単位": normalize_text(row.get("単位", "式")) or "式",
                    "単価": int(round(parse_money(row.get("見積単価")) or subtotal)),
                    "金額": int(round(parse_money(row.get("見積金額")) or subtotal)),
                    "備考": normalize_text(row.get("備考", "")),
                })
        summary_table = _copy_table_from_rows(summary_items, amount_key="金額", unit_key="単価")
        summary_diff = subtotal - int(round(pd.to_numeric(summary_table["金額（円）"], errors="coerce").fillna(0).sum()))
        if summary_diff and not summary_table.empty:
            idx = summary_table["金額（円）"].astype(float).idxmax()
            qty = _safe_float(summary_table.at[idx, "数量"], 1.0) or 1.0
            summary_table.at[idx, "金額（円）"] = int(summary_table.at[idx, "金額（円）"] + summary_diff)
            summary_table.at[idx, "単価（円）"] = int(round(summary_table.at[idx, "金額（円）"] / (qty or 1)))
        summary_out = pd.concat([summary_table, pd.DataFrame([{}]), _totals_table(subtotal, tax_rate)], ignore_index=True)
        sheets.append((sheet_name(f"{vendor_name} まとめ"), summary_out))

        vendor_details = detail_source[detail_source["見積元"].astype(str) == str(vendor_name)] if not detail_source.empty else pd.DataFrame()
        detail_table = _copy_table_from_rows([row.to_dict() for _, row in vendor_details.iterrows()], amount_key="見積金額", unit_key="見積単価")
        detail_subtotal = int(round(pd.to_numeric(detail_table["金額（円）"], errors="coerce").fillna(0).sum())) if not detail_table.empty else 0
        if detail_subtotal != subtotal and not detail_table.empty:
            idx = detail_table["金額（円）"].astype(float).idxmax()
            diff = subtotal - detail_subtotal
            qty = _safe_float(detail_table.at[idx, "数量"], 1.0) or 1.0
            detail_table.at[idx, "金額（円）"] = int(detail_table.at[idx, "金額（円）"] + diff)
            detail_table.at[idx, "単価（円）"] = int(round(detail_table.at[idx, "金額（円）"] / (qty or 1)))
        detail_out = pd.concat([detail_table, pd.DataFrame([{}]), _totals_table(subtotal, tax_rate)], ignore_index=True)
        sheets.append((sheet_name(f"{vendor_name} 明細"), detail_out))
    return sheets


def output_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in OUTPUT_COLUMNS:
        if col not in out.columns:
            out[col] = ""
    return out[OUTPUT_COLUMNS]


def numbers_detail_dataframe(df: pd.DataFrame) -> Tuple[pd.DataFrame, List[Dict[str, str]]]:
    """Numbers貼り付け用明細。中間データの全行・全順序を保持し、最終列だけに整える。"""
    source = output_dataframe(df)
    detail = pd.DataFrame(
        {
            "No": source["No"],
            "工事品目": source["品名"],
            "仕様": "",
            "数量": source["数量"],
            "単位": source["単位"],
            "単価": source["見積単価"],
            "金額": source["見積金額"],
            "備考": source["備考"],
        },
        index=source.index,
    )
    detail = detail[NUMBERS_OUTPUT_COLUMNS]
    issues: List[Dict[str, str]] = []
    if len(detail) != len(df):
        issues.append({
            "レベル": "停止",
            "内容": f"抽出明細：{len(df)}行 / 3枚目用明細：{len(detail)}行。出力用明細で{len(df) - len(detail)}行欠落しています。",
        })
    return detail, issues


def simple_detail_dataframe(detail_df: pd.DataFrame) -> Tuple[pd.DataFrame, List[Dict[str, str]]]:
    """簡易工事見積用。Numbersテンプレートへ値だけ貼るための固定6列表。"""
    if detail_df is None or detail_df.empty:
        return pd.DataFrame(columns=SIMPLE_DETAIL_COLUMNS), []
    source = output_dataframe(detail_df)
    simple = pd.DataFrame(
        {
            "商品名・工事名": source["品名"],
            "数量": pd.to_numeric(source["数量"], errors="coerce"),
            "単位": source["単位"],
            "単価（円）": pd.to_numeric(source["見積単価"], errors="coerce"),
            "金額（円）": pd.to_numeric(source["見積金額"], errors="coerce"),
            "備考": source["備考"],
        },
        index=source.index,
    )
    return simple[SIMPLE_DETAIL_COLUMNS], []
