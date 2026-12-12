"""NVDA settings for downloaded Classic Vocalizer voices."""

import threading

import wx
from gui import guiHelper
from gui.settingsDialogs import SettingsPanel
from logHandler import log

from synthDrivers.classicVocalizer import catalog, voices


def _activeSynth():
    import synthDriverHandler
    synth = synthDriverHandler.getSynth()
    return synth if getattr(synth, "name", None) == "classicVocalizer" else None


def _refreshVoices():
    synth = _activeSynth()
    if synth is not None:
        synth.refreshVoices()


def _releaseEngines(voiceIds):
    """Switch off a downloaded voice before deleting its files on Windows."""
    synth = _activeSynth()
    if synth is None:
        return True
    if synth.voice in {voiceId + "/enhanced" for voiceId in voiceIds}:
        synth.voice = synth.voice.removesuffix("/enhanced")
        synth.saveSettings()
    synth.cancel()
    return all(synth.releaseEngines(voiceId) for voiceId in voiceIds)


def _size(byteCount):
    if byteCount >= 1 << 30:
        return "%.1f GB" % (byteCount / float(1 << 30))
    return "%.0f MB" % (byteCount / float(1 << 20))


def _voiceList(helper, label, singleSelection=False):
    style = wx.LC_REPORT | (wx.LC_SINGLE_SEL if singleSelection else 0)
    control = helper.addLabeledControl(label, wx.ListCtrl, style=style, size=(580, 260))
    for index, (title, width) in enumerate((("Voice", 150), ("Release", 100),
                                             ("Language", 170), ("Size", 110))):
        control.InsertColumn(index, title, width=width)
    return control


def _addVoiceRow(control, release, locale, size):
    name = voices.voiceName(release, locale) or locale
    language = wx.Locale.FindLanguageInfo(locale.replace("-", "_"))
    index = control.InsertItem(control.GetItemCount(), name)
    control.SetItem(index, 1, voices.RELEASES[release]["label"])
    control.SetItem(index, 2, wx.Locale.GetLanguageName(language.Language) if language else locale)
    control.SetItem(index, 3, _size(size))


class ClassicVocalizerPanel(SettingsPanel):
    title = "Classic Vocalizer"

    def makeSettings(self, settingsSizer):
        helper = guiHelper.BoxSizerHelper(self, sizer=settingsSizer)
        self._list = _voiceList(helper, "&Installed enhanced voices:")
        self._list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._onSelect)
        self._list.Bind(wx.EVT_LIST_ITEM_DESELECTED, self._onSelect)

        buttons = guiHelper.ButtonHelper(wx.HORIZONTAL)
        self._add = buttons.addButton(self, label="&Add…")
        self._add.Bind(wx.EVT_BUTTON, self._onAdd)
        self._remove = buttons.addButton(self, label="&Remove")
        self._remove.Bind(wx.EVT_BUTTON, self._onRemove)
        helper.addItem(buttons.sizer)
        self._status = helper.addItem(wx.StaticText(self))
        self._installed = []
        self._fill()

    def _selected(self):
        selected = []
        row = self._list.GetFirstSelected()
        while row != -1:
            selected.append(self._installed[row])
            row = self._list.GetNextSelected(row)
        return selected

    def _onSelect(self, event=None):
        self._remove.Enable(self._list.GetSelectedItemCount() > 0)

    def _fill(self, select=()):
        self._list.DeleteAllItems()
        self._installed = sorted(voices.installed(), key=lambda entry: voices.voiceSortKey(*entry))
        for index, (release, locale) in enumerate(self._installed):
            _addVoiceRow(self._list, release, locale, voices.packSize(release, locale))
            if (release, locale) in select:
                self._list.Select(index)
        self._onSelect()
        if self._installed:
            count = len(self._installed)
            self._status.SetLabel("1 installed voice." if count == 1 else f"{count} installed voices.")
        else:
            self._status.SetLabel("No enhanced voices installed.")

    def _onAdd(self, event):
        dialog = AddVoicesDialog(self, onInstalled=lambda pack: self._fill([(pack.release, pack.locale)]))
        try:
            dialog.ShowModal()
        finally:
            dialog.Destroy()
            self._add.SetFocus()

    def _onRemove(self, event):
        selected = self._selected()
        if not selected:
            return
        if len(selected) == 1:
            release, locale = selected[0]
            name = voices.voiceName(release, locale) or locale
            label = voices.RELEASES[release]["label"]
            question = f"Remove {name} Enhanced ({label})?"
        else:
            question = f"Remove the {len(selected)} selected enhanced voices?"
        if wx.MessageBox(question, "Remove enhanced voices", wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                         self) != wx.YES:
            return
        if not _releaseEngines([f"{release}/{locale}" for release, locale in selected]):
            self._status.SetLabel("Some voices are still in use. Try removing them again.")
            return
        remaining = [(release, locale) for release, locale in selected
                     if not voices.removePack(release, locale)]
        _refreshVoices()
        self._fill(remaining)
        if remaining:
            self._status.SetLabel(f"Could not remove {len(remaining)} selected voices.")
        if not self._remove.IsEnabled():
            (self._list if self._installed else self._add).SetFocus()

    def onSave(self):
        pass

    def onPanelActivated(self):
        self._fill(self._selected())
        super().onPanelActivated()


class AddVoicesDialog(wx.Dialog):
    def __init__(self, parent, onInstalled):
        super().__init__(parent, title="Add enhanced voices")
        self._onInstalled = onInstalled
        self._worker = None
        self._stop = threading.Event()
        self._packs = []
        self._available = []
        self._catalogFailed = False
        self._closing = False

        helper = guiHelper.BoxSizerHelper(self, orientation=wx.VERTICAL)
        self._list = _voiceList(helper, "&Available enhanced voices:", singleSelection=True)
        self._list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._onSelect)
        self._list.Bind(wx.EVT_LIST_ITEM_DESELECTED, self._onSelect)

        buttons = guiHelper.ButtonHelper(wx.HORIZONTAL)
        self._downloadButton = buttons.addButton(self, label="&Download")
        self._downloadButton.Bind(wx.EVT_BUTTON, self._onAction)
        self._closeButton = buttons.addButton(self, id=wx.ID_CANCEL, label="&Close")
        self._closeButton.Bind(wx.EVT_BUTTON, self._onClose)
        helper.addItem(buttons.sizer)
        self._status = helper.addItem(wx.StaticText(self))
        self.SetSizerAndFit(helper.sizer)
        self.Bind(wx.EVT_CLOSE, self._onClose)
        self._list.SetFocus()
        self._loadCatalog()

    def _loadCatalog(self):
        self._catalogFailed = False
        self._downloadButton.SetLabel("&Download")
        self._downloadButton.Enable(False)
        self._status.SetLabel("Reading Apple’s voice catalogue…")

        def work():
            try:
                packs = catalog.fetch()
            except catalog.CatalogError as exc:
                wx.CallAfter(self._catalogResult, [], str(exc))
            else:
                wx.CallAfter(self._catalogResult, packs)

        threading.Thread(target=work, name="ClassicVocalizerCatalog", daemon=True).start()

    def _catalogResult(self, packs, error=None):
        if self._closing:
            return
        if error is not None:
            self._catalogFailed = True
            self._status.SetLabel(f"Could not read Apple’s catalogue: {error}")
            self._downloadButton.SetLabel("&Retry")
            self._downloadButton.Enable(True)
            return
        self._packs = packs
        self._fill()
        self._status.SetLabel("" if self._available else "All available enhanced voices are installed.")

    def _fill(self):
        row = self._list.GetFirstSelected()
        self._list.DeleteAllItems()
        self._available = [pack for pack in self._packs if not pack.installed]
        for pack in self._available:
            _addVoiceRow(self._list, pack.release, pack.locale, pack.downloadSize)
        if self._available:
            row = min(max(row, 0), len(self._available) - 1)
            self._list.Select(row)
            self._list.Focus(row)
        self._onSelect()

    def _onSelect(self, event=None):
        if self._worker is None and not self._catalogFailed:
            self._downloadButton.Enable(self._list.GetFirstSelected() >= 0)

    def _onAction(self, event):
        if self._worker is not None:
            self._stop.set()
            self._downloadButton.Enable(False)
            self._status.SetLabel("Stopping…")
        elif self._catalogFailed:
            self._loadCatalog()
        else:
            row = self._list.GetFirstSelected()
            if row >= 0:
                self._download(self._available[row])

    def _download(self, pack):
        name = voices.voiceName(pack.release, pack.locale) or pack.locale
        self._stop.clear()
        self._downloadButton.SetLabel("&Stop")
        self._status.SetLabel(f"Downloading {name}…")

        def progress(fraction):
            if not self._stop.is_set():
                message = (f"Unpacking {name}…" if fraction is None else
                           f"Downloading {name}: {int(fraction * 100)}%")
                wx.CallAfter(self._progress, message)

        def work():
            try:
                catalog.install(pack, onProgress=progress, shouldStop=self._stop.is_set)
            except Exception as exc:
                if self._stop.is_set():
                    message = f"Stopped downloading {name}."
                else:
                    log.exception("Classic Vocalizer: download failed")
                    message = f"Could not download {name}: {exc}"
                wx.CallAfter(self._finished, None, message)
            else:
                wx.CallAfter(self._finished, pack, f"Downloaded {name} Enhanced.")

        self._worker = threading.Thread(target=work, name="ClassicVocalizerDownload", daemon=True)
        self._worker.start()

    def _progress(self, message):
        if not self._closing:
            self._status.SetLabel(message)

    def _finished(self, pack, message):
        self._worker = None
        if pack is not None:
            _refreshVoices()
            self._onInstalled(pack)
        if self._closing:
            self.EndModal(wx.ID_CANCEL)
            return
        self._downloadButton.SetLabel("&Download")
        self._fill()
        self._status.SetLabel(message)
        self._list.SetFocus()

    def _onClose(self, event):
        self._closing = True
        self._stop.set()
        if self._worker is None:
            self.EndModal(wx.ID_CANCEL)
        else:
            self._downloadButton.Enable(False)
            self._closeButton.Enable(False)
            self._status.SetLabel("Stopping…")
