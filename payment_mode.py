import json
from enum import Enum
from pathlib import Path
from tempfile import NamedTemporaryFile


class PaymentMode(Enum):
    NEW_YEAR = ("new-year", "НГ", (1300, 1400, 1500, 1600), "половины и целые кратные тарифам")
    VIGNETTES = ("vignettes", "Виньетки", (1290, 1390, 1490, 1890), "половины тарифа, целые кратные и их сочетания")

    def __init__(self, key, label, tariffs, amount_rule):
        self.key = key
        self.label = label
        self.tariffs = tariffs
        self.amount_rule = amount_rule

    @property
    def tariff_label(self):
        return ", ".join(map(str, self.tariffs)) + " ₽"

    def data_path(self, path: Path) -> Path:
        if self is PaymentMode.NEW_YEAR:
            return path
        return path.with_stem(f"{path.stem}-{self.key}")


def load_payment_mode(path: Path) -> PaymentMode:
    try:
        key = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return PaymentMode.NEW_YEAR
    return next((mode for mode in PaymentMode if mode.key == key), PaymentMode.NEW_YEAR)


def save_payment_mode(path: Path, mode: PaymentMode) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(mode.key + "\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def validate_tariffs(values):
    tariffs = tuple(values)
    if not tariffs or any(type(value) is not int or value < 2 or value % 2 for value in tariffs):
        raise ValueError("Укажите положительные чётные суммы в рублях, чтобы половина тарифа оставалась целым числом.")
    if len(set(tariffs)) != len(tariffs):
        raise ValueError("Уберите повторяющиеся тарифы.")
    return tariffs


def load_tariffs(path: Path):
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    result = {}
    for mode in PaymentMode:
        values = stored.get(mode.key) if isinstance(stored, dict) else None
        try:
            result[mode] = validate_tariffs(values) if isinstance(values, list) else mode.tariffs
        except ValueError:
            result[mode] = mode.tariffs
    return result


def save_tariffs(path: Path, rates):
    data = {mode.key: validate_tariffs(rates[mode]) for mode in PaymentMode}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump(data, file, indent=2)
            file.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
