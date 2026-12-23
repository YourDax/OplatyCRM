import re
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QLabel,
    QMessageBox,
    QToolButton,
    QLineEdit,
    QSizePolicy,
)
from appearance import Appearance, ILLUSTRATED_THEMES, SCHEMES, save_appearance
from payment_mode import PaymentMode, save_tariffs, validate_tariffs
from qt_appearance import THEME_PREVIEW_SIZE, theme_preview_icon


class SettingsDialogActions:
    def show_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Оформление")
        layout = QFormLayout(dialog)
        design = QComboBox()
        design.addItem("Современный", "modern")
        design.addItem("Классический", "classic")
        design.setCurrentIndex(design.findData(self.appearance.design))
        layout.addRow("Дизайн", design)
        standard = QComboBox()
        standard.setPlaceholderText("Выбрана тема из каталога")
        standard.setAccessibleName("Стандартные темы")
        for key in ("system", "light", "dark"):
            standard.addItem(SCHEMES[key][0], key)
        standard.insertSeparator(standard.count())
        for key, (title, _) in SCHEMES.items():
            if key not in ILLUSTRATED_THEMES and standard.findData(key) == -1:
                standard.addItem(title, key)
        standard.setCurrentIndex(standard.findData(self.appearance.scheme))
        layout.addRow("Стандартные темы", standard)

        layout.addRow(QLabel("Темы с иллюстрациями"))
        gallery = QGridLayout()
        group = QButtonGroup(dialog)
        cards = {}
        for index, (key, theme) in enumerate(ILLUSTRATED_THEMES.items()):
            card = QToolButton()
            card.setObjectName("themeCard")
            card.setAccessibleName(theme.title)
            card.setText(theme.title)
            card.setIcon(theme_preview_icon(key, dialog.devicePixelRatioF()))
            card.setIconSize(THEME_PREVIEW_SIZE)
            card.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            card.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            card.setCheckable(True)
            group.addButton(card)
            cards[key] = card
            card.setChecked(key == self.appearance.scheme)
            gallery.addWidget(card, index // 4, index % 4)
            card.clicked.connect(lambda _checked, scheme=key: preview(scheme))
        layout.addRow(gallery)
        layout.addRow(self.button("Тарифы НГ и Виньеток…", lambda: self.show_tariffs(dialog)))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        previous = self.appearance

        def preview(scheme):
            standard.setCurrentIndex(standard.findData(scheme))
            if scheme in cards:
                cards[scheme].setChecked(True)
            elif group.checkedButton() is not None:
                group.setExclusive(False)
                group.checkedButton().setChecked(False)
                group.setExclusive(True)
            self.appearance = Appearance(design.currentData(), scheme)
            self.apply_appearance()

        design.currentIndexChanged.connect(lambda: preview(self.appearance.scheme))
        standard.activated.connect(lambda index: preview(standard.itemData(index)))
        if dialog.exec():
            try:
                save_appearance(self.own_appearance_path, self.appearance)
            except OSError as error:
                QMessageBox.warning(self, "Настройки", str(error))
                self.appearance = previous
        else:
            self.appearance = previous
        self.apply_appearance()

    def show_tariffs(self, parent=None):
        dialog = QDialog(parent or self)
        dialog.setWindowTitle("Тарифы НГ и Виньеток")
        dialog.setMinimumWidth(530)
        form = QFormLayout(dialog)
        fields = {}
        for mode in PaymentMode:
            field = QLineEdit(", ".join(map(str, self.tariff_settings[mode])))
            label = QLabel("Учитываются " + mode.amount_rule + ".")
            label.setWordWrap(True)
            fields[mode] = field
            form.addRow(mode.label + " (₽)", field)
            form.addRow("", label)
        help_text = QLabel("Перечислите базовые цены через запятую. Половины и кратные рассчитываются автоматически.")
        help_text.setWordWrap(True)
        form.addRow(help_text)

        def save():
            updated = {}
            for mode, field in fields.items():
                try:
                    parts = re.split(r"[,;\s]+", field.text().strip())
                    updated[mode] = validate_tariffs(int(part) for part in parts)
                except ValueError:
                    QMessageBox.warning(dialog, "Проверьте тарифы",
                                        f"{mode.label}: укажите разные положительные чётные суммы в рублях.")
                    field.setFocus()
                    return
            try:
                save_tariffs(self.tariff_path, updated)
            except OSError as error:
                QMessageBox.warning(dialog, "Тарифы", str(error))
                return
            tariffs_changed = updated != self.tariff_settings
            self.rebase_payment_edits(updated)
            self.tariff_settings = updated
            if tariffs_changed:
                self.undo_stack.clear()
                self.undo_button.setEnabled(False)
                self.request_refresh(preserve_crm=True, reconnect=True)
            dialog.accept()

        buttons = self.dialog_buttons(dialog, form)
        buttons.accepted.connect(save)
        reset = buttons.addButton("Вернуть стандартные", QDialogButtonBox.ButtonRole.ResetRole)

        def use_defaults():
            for mode, field in fields.items():
                field.setText(", ".join(map(str, mode.tariffs)))

        reset.clicked.connect(use_defaults)
        dialog.exec()
