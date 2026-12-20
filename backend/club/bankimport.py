"""토스뱅크 거래내역 CSV를 읽어 장부 거래로 넣을 안을 만든다 (관리자 화면 > 장부 거래 > 통장 내역 올리기).

토스 앱의 '거래내역서'는 비밀번호 걸린 엑셀로 나온다. scripts/toss_xlsx_to_csv.py로 풀어 CSV로 바꾼 뒤 올린다.
CSV 모양: 위에 안내문 몇 줄, 그다음 '거래 일시, 적요, 거래 유형, 거래 기관, 계좌번호, 거래 금액, 거래 후 잔액, 메모' 표.
상대방 계좌번호는 쓰지 않는다. 잔액은 미리보기 요약에 마지막 잔액만 보이고 저장하지 않는다.
"""
import csv
import hashlib
import io
import re
from datetime import date, datetime, timedelta

from .models import Member, Transaction

C = Transaction.Category
HEADER = "거래 일시"
VENUE_WORDS = ("대여", "대관", "스터디룸", "룸", "장소")  # 출금 메모에 있으면 장소 대여
VAULT_WORDS = ("모임 금고", "모임금고")  # 통장 안에서 금고로 옮긴 돈. 수입·지출이 아니다
MONTH_IN_NAME = re.compile(r"(?:^|[\s/,.(-])(\d{1,2})\s*월")  # '장원석 12월', '강민정 / 12월'


class ImportError_(ValueError):
    """올린 파일을 읽을 수 없을 때. 메시지를 그대로 화면에 보인다."""


def decode(raw):
    """CSV 바이트를 글자로. 스크립트가 만든 UTF-8, 엑셀이 저장한 CP949 둘 다."""
    for enc in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    raise ImportError_("파일 글자를 읽을 수 없어요. CSV 파일인지 확인해 주세요.")


def parse_when(text):
    for fmt in ("%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y.%m.%d %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text.strip(), fmt)
        except ValueError:
            pass
    return None


def period_end(text):
    """위 안내문 '조회기간, 2026.11.26 - 2026.12.20'의 끝 날짜. 없으면 None."""
    for row in csv.reader(io.StringIO(text)):
        if any("조회기간" in c for c in row):
            found = re.findall(r"(\d{4})[.-](\d{1,2})[.-](\d{1,2})", ",".join(row))
            return date(*map(int, found[-1])) if found else None
    return None


def read_rows(text):
    """표 부분만 [{when, name, kind, amount, memo, balance}]. 금액은 원 단위 정수(입금 +, 출금 -), 잔액은 없으면 None."""
    lines = list(csv.reader(io.StringIO(text)))
    head = next((i for i, row in enumerate(lines) if HEADER in [c.strip() for c in row]), None)
    if head is None:
        raise ImportError_("토스 거래내역 표를 찾지 못했어요. '거래 일시' 줄이 있는 토스뱅크 거래내역 CSV를 올려 주세요.")
    col = {c.strip(): i for i, c in enumerate(lines[head])}
    need = ["거래 일시", "적요", "거래 유형", "거래 금액"]
    if any(n not in col for n in need):
        raise ImportError_(f"표에 {', '.join(n for n in need if n not in col)} 칸이 없어요.")
    cell = lambda row, name: row[col[name]].strip() if name in col and col[name] < len(row) else ""
    rows = []
    for row in lines[head + 1:]:
        when = parse_when(cell(row, "거래 일시"))
        if when is None:  # 빈 줄, 아래쪽 안내문
            continue
        try:
            amount = round(float(cell(row, "거래 금액").replace(",", "")))
        except ValueError:
            continue
        try:
            balance = round(float(cell(row, "거래 후 잔액").replace(",", "")))
        except ValueError:
            balance = None
        if amount:
            rows.append({"when": when, "name": cell(row, "적요"), "kind": cell(row, "거래 유형"),
                         "amount": amount, "memo": cell(row, "메모"), "balance": balance})
    if not rows:
        raise ImportError_("표에 거래가 없어요. 조회 기간을 확인해 주세요.")
    return rows


def row_ref(row):
    """거래 하나를 가리키는 표시. 일시(초까지)·금액·적요가 같으면 같은 거래로 본다."""
    key = f"{row['when']:%Y-%m-%d %H:%M:%S}|{row['amount']}|{row['name']}"
    return "toss:" + hashlib.sha1(key.encode()).hexdigest()


def strip_month(name):
    """'강민정 / 12월' → '강민정'. 입금자명 뒤에 붙인 월과 구분 기호를 뗀다."""
    return re.sub(r"[\s/,.(-]*\d{1,2}\s*월.*$", "", name).strip(" /,.-(")


def dues_month(row):
    """회비 대상 월: 적요에 'N월'이 있으면 그 달(입금일 기준 가까운 해), 없으면 입금한 달."""
    when = row["when"]
    m = MONTH_IN_NAME.search(row["name"])
    if not m or not 1 <= int(m[1]) <= 12:
        return f"{when:%Y-%m}"
    month, year = int(m[1]), when.year
    if month - when.month > 6:  # 1월에 '12월' 회비 → 작년 12월
        year -= 1
    elif when.month - month > 6:  # 12월에 '1월' 회비 → 내년 1월
        year += 1
    return f"{year:04d}-{month:02d}"


def propose(rows):
    """행마다 장부에 넣을 안. 운영진이 미리보기에서 고친 뒤 넣는다.
    {ref, date, amount(양수), direction, name, bank_memo, include, category, member_id, member_name, dues_month, memo, note, done}
    이미 넣은 거래(done)는 장부에 있는 구분·회원·대상 월을 그대로 보인다 (요약 계산에 쓴다)."""
    members = {}
    for m in Member.objects.all():
        members.setdefault(m.name.replace(" ", ""), []).append(m)
    refs = [row_ref(r) for r in rows]
    done = {t.bank_ref: t for t in Transaction.objects.filter(bank_ref__in=refs).select_related("member")}
    out = []
    for r, ref in zip(rows, refs):
        income = r["amount"] > 0
        p = {"ref": ref, "date": r["when"].date(), "time": f"{r['when']:%H:%M}", "amount": abs(r["amount"]),
             "direction": "입금" if income else "출금", "name": r["name"], "bank_memo": r["memo"],
             "include": True, "category": "", "member_id": "", "member_name": "", "dues_month": "", "memo": r["memo"], "note": "",
             "done": ref in done}
        text = f"{r['name']} {r['memo']}"
        if any(w in text for w in VAULT_WORDS):
            p.update(include=False, category=C.OTHER_INCOME if income else C.OTHER_EXPENSE,
                     note="모임 금고로 옮긴 돈이라 건너뛰어요")
        elif "이자" in r["kind"] or r["name"] == "통장 이자":
            p.update(category=C.OTHER_INCOME, memo=r["memo"] or "통장 이자")
        elif income:
            found = members.get(strip_month(r["name"]).replace(" ", ""), [])
            p.update(category=C.DUES, dues_month=dues_month(r))
            if len(found) == 1:
                p["member_id"] = found[0].id
            else:
                p.update(include=False, note="같은 이름의 회원이 여럿이에요. 회원을 골라 주세요" if found
                         else "이름이 맞는 회원이 없어요. 회원을 고르거나 구분을 바꿔 주세요")
        else:
            p.update(category=C.VENUE if any(w in r["memo"] for w in VENUE_WORDS) else C.OTHER_EXPENSE,
                     memo=(f"{r['memo']} ({r['name']})" if r["memo"] else r["name"])[:200])
        if p["done"]:
            t = done[ref]
            p.update(include=False, note="이미 장부에 넣은 거래예요", category=t.category,
                     member_name=t.member.name if t.member else "", dues_month=t.dues_month)
        elif p["category"] == C.DUES and p["member_id"] and Transaction.objects.filter(
                category=C.DUES, member_id=p["member_id"], dues_month=p["dues_month"], bank_ref="").exists():
            p.update(include=False, note="이 회원의 이 달 회비가 손으로 이미 들어가 있어요. 중복이 아니면 체크하세요")
        elif not income and p["include"]:
            # 운영진이 먼저 손으로 넣은 같은 금액 지출 (예약일·영수증 날짜로 넣어 통장 날짜와 다를 수 있다)
            same = Transaction.objects.filter(category__in=Transaction.EXPENSES, amount=p["amount"], bank_ref="",
                                              date__range=(p["date"] - timedelta(days=14), p["date"] + timedelta(days=14))).first()
            if same:
                p.update(include=False, note=f"같은 금액의 지출이 손으로 이미 들어가 있어요 ({same.date:%m월 %d일} '{same.memo or same.get_category_display()}'). "
                                             "중복이 아니면 체크하세요")
        out.append(p)
    return out
