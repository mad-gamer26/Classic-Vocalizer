# Adds the Classic Vocalizer page to NVDA's Settings dialog.

import globalPluginHandler
from gui.settingsDialogs import NVDASettingsDialog

from .panel import ClassicVocalizerPanel


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
    def __init__(self):
        super().__init__()
        if ClassicVocalizerPanel not in NVDASettingsDialog.categoryClasses:
            NVDASettingsDialog.categoryClasses.append(ClassicVocalizerPanel)

    def terminate(self):
        try:
            NVDASettingsDialog.categoryClasses.remove(ClassicVocalizerPanel)
        except ValueError:
            pass
        super().terminate()
