import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "signal-cli"

  readonly property string glyph: "\u{F074E}" // MDI chat (Nerd Font)
  property bool connected: false
  property int unreadCount: 0

  FileView {
    id: stateFile
    path: Quickshell.env("HOME") + "/.config/omarchy/signal/state.json"
    watchChanges: true
    printErrors: false
    Component.onCompleted: reload()
    onLoaded: applyState()
    onFileChanged: applyState()

    function applyState() {
      try {
        var d = JSON.parse(text())
        root.connected = d.ok === true
        var total = 0
        var convs = d.conversations || []
        for (var i = 0; i < convs.length; i++)
          total += (convs[i] && convs[i].unread) || 0
        root.unreadCount = total
      } catch (e) {
        root.connected = false
        root.unreadCount = 0
      }
    }
  }

  Timer {
    interval: 2000
    repeat: true
    running: true
    onTriggered: stateFile.reload()
  }

  // ---- shape contract for Bar.findPanelWidget / summonBarWidget ----
  readonly property bool opened:
    panelLoader.item ? panelLoader.item.opened === true : false

  function open() {
    if (panelLoader.item && panelLoader.item.openFromHotkey)
      panelLoader.item.openFromHotkey()
  }

  function close() {
    if (panelLoader.item) panelLoader.item.close()
  }

  function togglePanel() {
    if (panelLoader.item && panelLoader.item.toggle)
      panelLoader.item.toggle()
  }

  readonly property real openPanelIndicatorWidth: button.implicitWidth
  readonly property real openPanelIndicatorHeight:
    Math.max(Style.space(10), Math.round(Style.bar.iconSlot * 0.55))

  readonly property bool popoutSwitchClosing:
    panelLoader.item ? panelLoader.item.popoutSwitchClosing === true : false

  function closeForPopoutSwitch() {
    if (panelLoader.item) panelLoader.item.closeForPopoutSwitch()
  }

  function injectPanel() {
    var target = panelLoader.item
    if (!target) return
    if ("bar" in target) target.bar = root.bar
    if ("settings" in target) target.settings = root.settings
    if ("anchorItem" in target) target.anchorItem = button
    if ("hostWidget" in target) target.hostWidget = root
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onBarChanged: injectPanel()
  onSettingsChanged: injectPanel()

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.glyph
    tooltipText: root.connected
      ? "Signal" + (root.unreadCount > 0 ? " (" + root.unreadCount + " unread)" : "")
      : "Signal (offline)"

    Rectangle {
      id: badge
      visible: root.unreadCount > 0 && root.setting("showUnreadBadge", true)
      width: Math.max(Style.space(14), badgeLabel.implicitWidth + Style.space(8))
      height: width
      radius: width / 2
      color: Color.accent
      anchors.top: parent.top
      anchors.right: parent.right
      anchors.topMargin: -Style.space(2)
      anchors.rightMargin: -Style.space(2)

      Text {
        id: badgeLabel
        anchors.centerIn: parent
        text: root.unreadCount > 99 ? "99+" : String(root.unreadCount)
        color: "white"
        font.pixelSize: Math.max(9, Style.font.caption - 1)
        font.bold: true
      }
    }

    onPressed: function (b) {
      if (b === Qt.MiddleButton) {
        // reserved for mark-all-read (bridge CLI)
      } else {
        root.togglePanel()
      }
    }
  }

  Loader {
    id: panelLoader
    active: true
    source: Qt.resolvedUrl("Panel.qml")
    visible: false
    onLoaded: {
      root.injectPanel()
      Qt.callLater(root.injectPanel)
    }
  }
}
