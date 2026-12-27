"""Dark gaming Qt6 stylesheet inspired by modern PC-to-mobile keymappers."""

DARK_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #0d1117;
    color: #e6edf3;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}

QFrame#TopBar, QFrame#SidePanel, QFrame#LogPanel {
    background-color: #161b22;
    border: 1px solid #262c36;
    border-radius: 8px;
}

QGroupBox {
    background-color: #131820;
    border: 1px solid #262c36;
    border-radius: 7px;
    margin-top: 12px;
    padding: 10px 8px 8px 8px;
    font-weight: 600;
    color: #9ecbff;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
}

QPushButton {
    background-color: #21262d;
    color: #e6edf3;
    border: 1px solid #363d49;
    border-radius: 6px;
    padding: 6px 11px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #2d333b;
    border-color: #58a6ff;
}

QPushButton:pressed {
    background-color: #1b2027;
}

QPushButton:disabled {
    color: #6e7681;
    background-color: #161b22;
    border-color: #21262d;
}

QPushButton#PrimaryBtn {
    background-color: #1f6feb;
    border: 1px solid #388bfd;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#PrimaryBtn:hover {
    background-color: #388bfd;
}

QPushButton#DangerBtn {
    background-color: #7f1d1d;
    border: 1px solid #dc2626;
    color: #fecaca;
}

QPushButton#DangerBtn:hover {
    background-color: #991b1b;
}

QPushButton#ModeActiveBtn {
    background-color: #0e7490;
    border: 1px solid #22d3ee;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#PlayActiveBtn {
    background-color: #15803d;
    border: 1px solid #22c55e;
    color: #ffffff;
    font-weight: 600;
}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
    background-color: #0d1117;
    color: #e6edf3;
    border: 1px solid #30363d;
    border-radius: 5px;
    padding: 4px 7px;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: #38bdf8;
}

QSlider::groove:horizontal {
    height: 6px;
    background: #21262d;
    border-radius: 3px;
}

QSlider::handle:horizontal {
    background: #38bdf8;
    width: 14px;
    margin: -4px 0;
    border-radius: 7px;
}

QTabWidget::pane {
    border: 1px solid #262c36;
    border-radius: 6px;
    background: #161b22;
}

QTabBar::tab {
    background: #161b22;
    color: #8b949e;
    padding: 6px 12px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 2px;
}

QTabBar::tab:selected {
    background: #21262d;
    color: #38bdf8;
    font-weight: 600;
}

QStatusBar {
    background-color: #161b22;
    border-top: 1px solid #262c36;
    color: #c9d1d9;
}

QLabel#BadgeAdminOk {
    background-color: #14532d;
    color: #86efac;
    border-radius: 4px;
    padding: 2px 7px;
    font-weight: 600;
}

QLabel#BadgeAdminWarn {
    background-color: #78350f;
    color: #fde68a;
    border-radius: 4px;
    padding: 2px 7px;
    font-weight: 600;
}
"""
