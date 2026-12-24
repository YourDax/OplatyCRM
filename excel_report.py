from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.worksheet import Worksheet

from payment_mode import PaymentMode
from payments import DailyReport, SchoolPayments
from reconciliation import CONFIRMED_MATCHES, Reconciliation


NAVY = "162A45"
TEAL = "09796F"
INK = "243753"
MUTED = "526780"
PALE = "E4F4F1"
STRIPE = "F0F5FB"
WHITE = "FFFFFF"
AMBER = "FFF2D6"
TARIFF_BLUE = "D9ECFF"
RUBLES = '#,##0 "₽"'


def write_cell(sheet, row, column, value, *, fill=None, color=INK, bold=False, size=11):
    cell = sheet.cell(row, column)
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"
    cell.font = Font(name="Arial", size=size, bold=bold, color=color)
    cell.alignment = Alignment(vertical="center", wrap_text=True)
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)
    return cell


def formula(sheet, row, column, expression, *, money=False, fill=None):
    cell = write_cell(sheet, row, column, expression, fill=fill, bold=True)
    cell.data_type = "f"
    if money:
        cell.number_format = RUBLES
    return cell


def band(sheet, row, text, cols, *, fill=NAVY, color=WHITE, size=13, height=28):
    sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=cols)
    write_cell(sheet, row, 1, text, fill=fill, color=color, bold=True, size=size)
    sheet.row_dimensions[row].height = height


def headers(sheet, row, labels):
    for column, label in enumerate(labels, 1):
        write_cell(sheet, row, column, label, fill=NAVY, color=WHITE, bold=True)
    sheet.row_dimensions[row].height = 23


def configure(sheet, widths, freeze, tab_color):
    sheet.sheet_view.showGridLines = False
    sheet.sheet_format.defaultRowHeight = 19
    sheet.freeze_panes = freeze
    sheet.sheet_properties.tabColor = tab_color
    for column, width in zip("ABCD", widths):
        sheet.column_dimensions[column].width = width
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0


def link(cell, target, tooltip):
    cell.hyperlink = Hyperlink(ref=cell.coordinate, location=target, tooltip=tooltip)
    cell.font = Font(name="Arial", size=11, color=TEAL, bold=True, underline="single")


def school_title(name: str, used_names: set[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\]", " ", name).strip(" '") or "Школа"
    number = 1
    title = base[:31].rstrip(" '")
    while title.casefold() in used_names:
        number += 1
        suffix = f" ({number})"
        title = base[:31 - len(suffix)].rstrip(" '") + suffix
    used_names.add(title.casefold())
    return title


def write_school(sheet: Worksheet, school: SchoolPayments, day: str, mode: PaymentMode, *, tariffs=None) -> None:
    tariffs = mode.tariffs if tariffs is None else tariffs
    configure(sheet, (43, 19, 26), "A5", TEAL)
    band(sheet, 1, school.name, 3, size=17, height=38)
    band(sheet, 2, f"Оплаты за {day}", 3, fill=STRIPE, color=MUTED, size=11)
    write_cell(sheet, 3, 1, "Всего по школе", fill=PALE, bold=True)
    link(write_cell(sheet, 4, 1, "← К сводке"), "'Сводка'!A1", "Открыть сводку")
    sheet.column_dimensions["D"].hidden = True

    row = 6
    for group in school.classes:
        band(sheet, row, group.label, 3, fill=TEAL, height=25)
        headers(sheet, row + 1, ("Фамилия", "Оплачено, ₽", "Позиций в заказе"))
        row += 2
        first = row
        for payment in group.payments:
            fill = STRIPE if (row - first) % 2 == 0 else WHITE
            if payment.needs_tariff_review(tariffs):
                fill = TARIFF_BLUE if payment.is_half_or_multiple(tariffs) else AMBER
            name_cell = write_cell(sheet, row, 1, payment.surname, fill=fill)
            name_cell.comment = Comment(payment.name, "Имя в выгрузке")
            write_cell(sheet, row, 2, payment.amount, fill=fill).number_format = RUBLES
            quantity = payment.quantity if payment.quantity and payment.quantity > 1 else None
            write_cell(sheet, row, 3, quantity, fill=fill, bold=quantity is not None)
            sheet.cell(row, 4, 1)
            row += 1
        write_cell(sheet, row, 1, "Итого по классу", fill=PALE, bold=True)
        total_expr = f"=SUM(B{first}:B{row - 1})" if group.payments else "=0"
        count_expr = f"=COUNTA(A{first}:A{row - 1})" if group.payments else "=0"
        formula(sheet, row, 2, total_expr, money=True, fill=PALE)
        count = formula(sheet, row, 3, count_expr, fill=PALE)
        count.number_format = '0 "опл."'
        row += 2

    formula(sheet, 3, 2, f'=SUMIF(D6:D{row - 1},1,B6:B{row - 1})', money=True, fill=PALE)
    formula(sheet, 3, 3, f'=COUNTIF(D6:D{row - 1},1)', fill=PALE).number_format = '0 "опл."'
    sheet.print_options.horizontalCentered = True
    sheet.print_area = f"A1:C{row - 2}"


def create_workbook(report: DailyReport, comparison: Reconciliation | None = None) -> Workbook:
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Сводка"
    period = report.period
    day = period.label()
    multi_day = period.start != period.end
    empty_message = "За этот период подходящих оплат нет" if multi_day else "За эту дату подходящих оплат нет"
    configure(summary, (58, 18, 19, 23), "A6", NAVY)
    band(summary, 1, f"Оплаты по школам · {report.mode.label}", 4, size=18, height=39)
    band(summary, 2, day, 4, fill=STRIPE, color=MUTED, size=12)
    tariff_label = ", ".join(map(str, report.tariffs))
    band(summary, 3, f"Тарифы {tariff_label} ₽ · {report.mode.amount_rule}",
         4, fill=WHITE, color=MUTED, size=10, height=23)
    headers(summary, 5, ("Школа", "Классов и групп", "Оплат", "Сумма, ₽"))
    used_names = {"сводка", "проверить", "сверка с должниками", "проверить сделки", "history"}
    row = 6
    for school in report.schools:
        title = school_title(school.name, used_names)
        target = quote_sheetname(title)
        write_school(workbook.create_sheet(title), school, day, report.mode, tariffs=report.tariffs)
        fill = STRIPE if row % 2 == 0 else WHITE
        link(write_cell(summary, row, 1, school.name, fill=fill), f"{target}!A1", "Открыть списки")
        write_cell(summary, row, 2, len(school.classes), fill=fill)
        formula(summary, row, 3, f"={target}!C3", fill=fill)
        formula(summary, row, 4, f"={target}!B3", money=True, fill=fill)
        summary.row_dimensions[row].height = 32
        row += 1

    if report.schools:
        write_cell(summary, row, 1, "Итого за период" if multi_day else "Итого за день", fill=PALE, bold=True)
        for column, letter in enumerate("BCD", 2):
            formula(summary, row, column, f"=SUM({letter}6:{letter}{row - 1})",
                    money=letter == "D", fill=PALE)
        summary.row_dimensions[row].height = 24
    else:
        band(summary, row, empty_message, 4, fill=STRIPE, color=INK)

    if report.review:
        check = workbook.create_sheet("Проверить")
        configure(check, (25, 12, 28, 62), "A4", "D99B2B")
        band(check, 1, "Строки для проверки", 4, fill=AMBER, color=INK, size=16, height=32)
        link(write_cell(check, 2, 1, "← К сводке"), "'Сводка'!A1", "Открыть сводку")
        headers(check, 3, ("Исходный лист", "Строка", "Номер заказа", "Причина"))
        for index, issue in enumerate(report.review, 4):
            values = (issue.sheet, issue.row, issue.order_id, issue.reason)
            for column, value in enumerate(values, 1):
                write_cell(check, index, column, value, fill=STRIPE if index % 2 == 0 else WHITE)
            check.row_dimensions[index].height = 28
        link(write_cell(summary, row + 2, 1, f"Строк для проверки: {len(report.review)}", fill=AMBER),
             "'Проверить'!A1", "Открыть строки для проверки")
    if comparison is not None:
        write_reconciliation(workbook, comparison, day, report.mode, tariffs=report.tariffs,
                             empty_message=empty_message)
        link(write_cell(summary, row + 4, 1, "Открыть сверку с должниками", fill=PALE, bold=True),
             "'Сверка с должниками'!A1", "Открыть сверку с должниками")
    return workbook


def write_reconciliation(workbook: Workbook, comparison: Reconciliation, day: str, mode: PaymentMode, *,
                         tariffs=None, empty_message="За эту дату подходящих оплат нет") -> None:
    tariffs = mode.tariffs if tariffs is None else tariffs
    sheet = workbook.create_sheet("Сверка с должниками")
    widths = (38, 17, 29, 17, 13, 16, 20, 29, 33, 48)
    configure(sheet, widths[:4], "C6", TEAL)
    for column, width in enumerate(widths[4:], 5):
        sheet.column_dimensions[get_column_letter(column)].width = width
    band(sheet, 1, f"Сверка с должниками · {mode.label} · {day}", 10, size=17, height=35)
    band(sheet, 2, f"Сделок: {comparison.deal_count} · Оплат: {len(comparison.rows)}",
         10, fill=STRIPE, color=MUTED, size=11)
    link(write_cell(sheet, 3, 1, "← К сводке"), "'Сводка'!A1", "Открыть сводку")
    headers(sheet, 5, ("Школа", "Класс", "Имя в оплате", "Оплачено, ₽", "Позиций",
                       "ID сделки", "Источник списка", "Имя в списке", "Результат сверки", "Что проверить"))
    for row, item in enumerate(comparison.rows, 6):
        payment = item.payment
        values = (
            payment.school, " ".join(part for part in (payment.grade, payment.letter) if part),
            payment.name, payment.amount, payment.quantity if (payment.quantity or 0) > 1 else None,
            item.deal.deal_id if item.deal else "", item.deal.source if item.deal else "",
            item.matched_name, item.status, item.detail,
        )
        for column, value in enumerate(values, 1):
            fill = STRIPE if row % 2 == 0 else WHITE
            if column == 9:
                fill = PALE if item.status in CONFIRMED_MATCHES else AMBER
            elif column == 4 and payment.needs_tariff_review(tariffs):
                fill = TARIFF_BLUE if payment.is_half_or_multiple(tariffs) else AMBER
            cell = write_cell(sheet, row, column, value, fill=fill)
            if column == 4:
                cell.number_format = RUBLES
        sheet.row_dimensions[row].height = 30
    if comparison.rows:
        sheet.auto_filter.ref = f"A5:J{5 + len(comparison.rows)}"
    else:
        band(sheet, 6, empty_message, 10, fill=STRIPE, color=INK)

    if comparison.issues:
        check = workbook.create_sheet("Проверить сделки")
        configure(check, (19, 51, 56), "A4", "D99B2B")
        band(check, 1, "Сделки amoCRM для проверки", 3, fill=AMBER, color=INK, size=16, height=32)
        link(write_cell(check, 2, 1, "← К сверке"), "'Сверка с должниками'!A1", "Открыть сверку")
        headers(check, 3, ("ID сделки", "Название сделки", "Причина"))
        for row, issue in enumerate(comparison.issues, 4):
            for column, value in enumerate((issue.deal_id, issue.title, issue.reason), 1):
                write_cell(check, row, column, value, fill=STRIPE if row % 2 == 0 else WHITE)
            check.row_dimensions[row].height = 24
        check.auto_filter.ref = f"A3:C{3 + len(comparison.issues)}"
        link(write_cell(sheet, 3, 3, f"Проверить сделки: {len(comparison.issues)}", fill=AMBER),
             "'Проверить сделки'!A1", "Открыть сделки для проверки")


def save_report(report: DailyReport, path: Path, comparison: Reconciliation | None = None) -> None:
    workbook = create_workbook(report, comparison)
    fd, filename = tempfile.mkstemp(suffix=".xlsx", prefix=".oplati-", dir=path.parent)
    os.close(fd)
    try:
        workbook.save(filename)
        os.replace(filename, path)
    finally:
        workbook.close()
        Path(filename).unlink(missing_ok=True)
