"""비밀번호 걸린 토스뱅크 거래내역 엑셀을 풀어 같은 폴더에 CSV로 저장한다.
관리자 화면 > 장부 거래 > 통장 내역 올리기에 이 CSV를 올린다. 운영진 PC에서만 쓰고 서버에는 필요 없다.
비밀번호는 화면에 보이지 않게 직접 입력받고, 어디에도 저장하지 않는다.

준비 (처음 한 번):
  python3 -m venv ~/.toss-venv
  ~/.toss-venv/bin/pip install --only-binary=cryptography msoffcrypto-tool openpyxl
사용:
  ~/.toss-venv/bin/python scripts/toss_xlsx_to_csv.py <xlsx 파일 경로>"""
import csv
import getpass
import io
import sys
from pathlib import Path

import msoffcrypto
import warnings

import openpyxl

warnings.filterwarnings("ignore", module="openpyxl")  # 토스 파일에 기본 서식이 없다는 경고. 내용과 무관

src = Path(sys.argv[1])
pw = getpass.getpass(f"{src.name} 비밀번호 (입력해도 화면에 안 보여요): ")
plain = io.BytesIO()
with src.open("rb") as f:
    office = msoffcrypto.OfficeFile(f)
    try:
        office.load_key(password=pw)
        office.decrypt(plain)
    except Exception:
        sys.exit("비밀번호가 맞지 않거나 파일을 풀 수 없어요. 다시 실행해 주세요.")

# read_only를 쓰지 않는다: 토스 파일은 표 크기 정보가 없어 읽기 전용 모드에서는 A1 한 칸만 읽힌다
book = openpyxl.load_workbook(plain, data_only=True)
print("시트:", ", ".join(f"{s.title}({s.max_row}줄 x {s.max_column}칸)" for s in book.worksheets))
for sheet in book.worksheets:
    out = src.with_name(f"{src.stem}{'' if len(book.worksheets) == 1 else '_' + sheet.title}.csv")
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        rows = 0
        for row in sheet.iter_rows(values_only=True):
            w.writerow(["" if v is None else v for v in row])
            rows += 1
    print(f"저장했어요: {out} ({rows}줄)")
