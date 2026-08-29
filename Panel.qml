import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui
import "Model.js" as Model

// Signal CLI conversation panel.
// Reads state.json written by the signal-bridge.py daemon (SSE → JSON).
// Data is updated via the file's `watchChanges` plus a periodic poll as
// a fallback for systems where inotify is unavailable.
Panel {
    id: root
    moduleName: "signal-cli"
    ipcTarget: "signal-cli"
    manageIpc: false

    property var anchorItem: null
    property var hostWidget: null
    readonly property var barIdentity: hostWidget || root

    property bool openedFromHotkey: false

    // --- conversation state ---
    property var conversations: []
    property int selectedIndex: 0
    property bool viewing: false
    property string filterText: ""

    // --- send state ---
    property bool sending: false
    property string sendError: ""
    property string composerText: ""

    // --- computed ---
    readonly property string fontFam: bar ? bar.fontFamily : "sans-serif"

    readonly property int unreadTotal: {
        var total = 0
        for (var i = 0; i < conversations.length; i++)
            total += conversations[i].unread || 0
        return total
    }

    readonly property var stateData: {
        var d = null
        try {
            var raw = stateFile ? stateFile.text() : ""
            if (raw) d = JSON.parse(raw)
        } catch (e) { }
        return d
    }

    readonly property color fg: bar ? bar.foreground : Color.foreground

    readonly property var selectedConversation: {
        var convs = root.filteredConversations
        if (selectedIndex >= 0 && selectedIndex < convs.length)
            return convs[selectedIndex]
        return null
    }

    readonly property var filteredConversations: {
        var convs = root.conversations
        if (filterText === "") return convs
        var q = filterText.toLowerCase()
        var out = []
        for (var i = 0; i < convs.length; i++) {
            var c = convs[i]
            var name = (c.title || c.name || c.number || c.id || "").toLowerCase()
            var msg = (c.preview || c.lastMessage || "").toLowerCase()
            if (name.indexOf(q) >= 0 || msg.indexOf(q) >= 0)
                out.push(c)
        }
        return out
    }

    // ------------------------------------------------ actions

    function open() {
        openedFromHotkey = false
        root.controller.show()
        stateFile.reload()
    }

    function openFromHotkey() {
        openedFromHotkey = true
        root.controller.show()
        stateFile.reload()
    }

    function close() {
        root.controller.hide()
    }

    function toggle() {
        if (root.opened) root.close()
        else root.openFromHotkey()
    }

    function switchPanel(direction) {
        if (bar && bar.switchPanelFrom)
            bar.switchPanelFrom(root.barIdentity, direction)
    }

    function setCenterHoverRevealSuppressed(value) {
        if (bar && "centerHoverRevealSuppressed" in bar)
            bar.centerHoverRevealSuppressed = value
    }

    function convId(conv) {
        return conv.id || conv.number || ""
    }

    function selectConversation(index) {
        var convs = root.filteredConversations
        if (index < 0 || index >= convs.length) return
        root.selectedIndex = index
        root.viewing = true
        root.filterText = ""
        // mark read via bridge
        readProc.running = false
        readProc.command = [
            "omarchy-signal", "read", root.convId(convs[index])
        ]
        readProc.running = true
    }

    function sendMessage() {
        var conv = root.selectedConversation
        var text = root.composerText.trim()
        if (!conv || !text) return
        root.composerText = ""
        if (composerField) composerField.text = ""
        root.sending = true
        root.sendError = ""
        sendProc.running = false
        sendProc.command = [
            "omarchy-signal", "send", root.convId(conv), text
        ]
        sendProc.running = true
    }

    // ------------------------------------------------ data loading

    FileView {
        id: stateFile
        path: Quickshell.env("HOME") + "/.config/omarchy/signal/state.json"
        watchChanges: true
        printErrors: false
        Component.onCompleted: root.loadState()
        onLoaded: root.loadState()
        onFileChanged: root.loadState()
    }

    function loadState() {
        try {
            var raw = stateFile.text()
            if (!raw) return
            var d = JSON.parse(raw)
            if (d && Array.isArray(d.conversations)) {
                root.conversations = d.conversations
            }
        } catch (e) {
            // keep last-good data
        }
    }

    Timer {
        interval: 5000
        repeat: true
        running: root.opened
        onTriggered: root.loadState()
    }

    // ------------------------------------------------ processes

    Process {
        id: readProc
        onExited: function(code) {
            if (code === 0) root.loadState()
        }
    }

    Process {
        id: sendProc
        onExited: function(code) {
            root.sending = false
            if (code === 0) {
                root.loadState()
            } else {
                root.sendError = "Send failed (exit " + code + ")"
            }
        }
    }

    // ------------------------------------------------ IPC

    IpcHandler {
        target: "signal-cli"

        function open() { root.openFromHotkey() }
        function close() { root.close() }
        function toggle() { root.toggle() }
        function refresh() { root.loadState() }
        function clearAll() {
            readProc.running = false
            readProc.command = [
                "omarchy-signal", "read-all"
            ]
            readProc.running = true
        }
    }

    // ------------------------------------------------ UI

    KeyboardPanel {
        id: panel
        anchorItem: root.anchorItem
        owner: root.barIdentity
        bar: root.bar
        open: root.opened
        centerOnBar: true
        focusTarget: keyCatcher
        contentWidth: panel.fittedContentWidth(Style.space(780))
        contentHeight: panel.fittedContentHeight(
            root.viewing ? Style.space(470) : contentCol.implicitHeight,
            Style.space(560))

        PanelKeyCatcher {
            id: keyCatcher
            anchors.fill: parent
            blocked: root.viewing && (composerField.activeFocus || composerField.focus)

            onMoveRequested: function (dx, dy) {
                if (root.viewing) {
                    // scroll messages
                    if (dy > 0) msgList.contentY = Math.min(
                        msgList.contentY + Style.space(48),
                        msgList.contentHeight)
                    else if (dy < 0) msgList.contentY = Math.max(
                        0, msgList.contentY - Style.space(48))
                    return
                }
                var count = root.filteredConversations.length
                if (count === 0) return
                if (dy > 0)
                    root.selectedIndex = Math.min(root.selectedIndex + 1, count - 1)
                else if (dy < 0)
                    root.selectedIndex = Math.max(0, root.selectedIndex - 1)
            }

            onActivateRequested: {
                if (!root.viewing) root.selectConversation(root.selectedIndex)
            }

            onReturnRequested: {
                if (root.viewing) root.sendMessage()
                else root.selectConversation(root.selectedIndex)
            }

            onCloseRequested: root.close()

            onTabRequested: function (direction) {
                if (root.viewing && direction > 0)
                    composerField.forceActiveFocus()
                else
                    keyCatcher.forceActiveFocus()
            }

            onTextKey: function (ch) {
                if (root.viewing) {
                    composerField.forceActiveFocus()
                    composerField.text += ch
                } else {
                    root.filterText += ch
                }
            }

            // ---------- content ----------

            Column {
                id: contentCol
                width: parent.width
                spacing: 0

                // ===== header =====
                RowLayout {
                    anchors.left: parent.left
                    anchors.leftMargin: Style.space(12)
                    anchors.right: parent.right
                    anchors.rightMargin: Style.space(12)
                    spacing: Style.space(8)

                    Text {
                        text: root.viewing
                              ? (root.selectedConversation ? Model.displayName(root.selectedConversation) : "")
                              : "Signal"
                        color: root.fg
                        font.family: root.fontFam
                        font.pixelSize: Style.font.title
                        font.bold: true
                    }
                    Item { Layout.fillWidth: true }
                    Text {
                        visible: !root.viewing && root.conversations.length > 0
                        text: root.conversations.length > 0
                              ? root.conversations.length + " chats" : ""
                        color: root.fg
                        opacity: 0.5
                        font.family: root.fontFam
                        font.pixelSize: Style.font.caption
                    }
                    Text {
                        visible: root.unreadTotal > 0 && !root.viewing
                        text: root.unreadTotal + " unread"
                        color: Color.accent
                        font.family: root.fontFam
                        font.pixelSize: Style.font.caption
                        font.bold: true
                    }
                }

                // ===== search / filter row =====
                RowLayout {
                    anchors.left: parent.left
                    anchors.leftMargin: Style.space(12)
                    anchors.right: parent.right
                    anchors.rightMargin: Style.space(12)
                    spacing: Style.space(6)

                    Item {
                        Layout.fillWidth: true
                        height: Style.space(32)

                        Rectangle {
                            anchors.fill: parent
                            anchors.margins: -Style.space(1)
                            radius: Style.cornerRadius
                            color: Util.alpha(root.fg, 0.06)
                        }
                        TextField {
                            id: searchField
                            anchors.fill: parent
                            placeholderText: "Search conversations…"
                            color: root.fg
                            font.family: root.fontFam
                            font.pixelSize: Style.font.bodySmall
                            background: null
                            onTextChanged: root.filterText = text
                            Keys.onPressed: function (ev) {
                                if (ev.key === Qt.Key_Escape) {
                                    clear()
                                    keyCatcher.forceActiveFocus()
                                    ev.accepted = true
                                }
                            }
                        }
                    }

                    Item {
                        visible: root.unreadTotal > 0
                        width: clearAllText.implicitWidth + Style.space(12)
                        height: Style.space(32)

                        Text {
                            id: clearAllText
                            anchors.verticalCenter: parent.verticalCenter
                            text: "Mark all read"
                            color: root.fg
                            opacity: 0.7
                            font.family: root.fontFam
                            font.pixelSize: Style.font.caption
                        }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: IpcHandler.clearAll()
                        }
                    }
                }

                // ===== body: conversation list (left) + chat (right) =====
                RowLayout {
                    id: bodyRow
                    anchors.left: parent.left
                    anchors.leftMargin: Style.space(12)
                    anchors.right: parent.right
                    anchors.rightMargin: Style.space(12)
                    // explicit height: a ListView's fillHeight is invisible to
                    // Column.implicitHeight and would collapse the panes to zero.
                    height: root.viewing
                            ? Style.space(380)
                            : Math.min(Style.space(340),
                                       convList.contentHeight + Style.space(8))
                    spacing: Style.space(12)

                    // ---------- left: conversation list ----------
                    ColumnLayout {
                        Layout.preferredWidth: Style.space(250)
                        Layout.fillWidth: !root.viewing
                        Layout.fillHeight: true
                        spacing: Style.space(4)

                        ListView {
                            id: convList
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            topMargin: Style.space(4)
                            clip: true
                            spacing: Style.space(2)
                            model: root.filteredConversations

                            highlight: Rectangle {
                                radius: Style.cornerRadius
                                color: Style.hoverFillFor(root.fg, Color.accent)
                            }

                            delegate: Item {
                                width: convList.width
                                height: Style.space(52)
                                required property int index
                                required property var modelData

                                Rectangle {
                                    anchors.fill: parent
                                    anchors.margins: Style.space(2)
                                    visible: index === root.selectedIndex
                                    color: Style.hoverFillFor(root.fg, Color.accent)
                                    radius: Style.cornerRadius
                                }

                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.selectConversation(index)
                                }

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: Style.space(10)
                                    anchors.rightMargin: Style.space(10)
                                    spacing: Style.space(8)

                                    // avatar circle
                                    Rectangle {
                                        Layout.preferredWidth: Style.space(30)
                                        Layout.preferredHeight: Style.space(30)
                                        radius: Style.space(15)
                                        color: Model.avatarColor(modelData.title || modelData.name || modelData.id || modelData.number)

                                        Text {
                                            anchors.centerIn: parent
                                            text: Model.initials(Model.displayName(modelData))
                                            color: "white"
                                            font.family: root.fontFam
                                            font.pixelSize: Style.font.caption
                                            font.bold: true
                                        }
                                    }

                                    Column {
                                        Layout.fillWidth: true
                                        spacing: Style.space(2)

                                        Text {
                                            text: Model.displayName(modelData)
                                            color: root.fg
                                            font.family: root.fontFam
                                            font.pixelSize: Style.font.bodySmall
                                            font.bold: (modelData.unread || 0) > 0
                                            elide: Text.ElideRight
                                            width: parent.width
                                        }
                                        Text {
                                            text: Model.previewOf(modelData, 34)
                                            color: root.fg
                                            opacity: 0.55
                                            font.family: root.fontFam
                                            font.pixelSize: Style.font.caption
                                            elide: Text.ElideRight
                                            width: parent.width
                                        }
                                    }

                                    Text {
                                        Layout.alignment: Qt.AlignTop
                                        text: Model.timeAgo(modelData.timestamp)
                                        color: root.fg
                                        opacity: (modelData.unread || 0) > 0 ? 0.9 : 0.45
                                        font.family: root.fontFam
                                        font.pixelSize: Style.font.caption
                                        font.bold: (modelData.unread || 0) > 0
                                    }
                                }
                            }
                        }

                        // empty state
                        Column {
                            visible: root.conversations.length === 0
                            Layout.fillWidth: true
                            spacing: Style.space(8)

                            Text {
                                anchors.horizontalCenter: parent.horizontalCenter
                                text: "No conversations yet"
                                color: root.fg
                                opacity: 0.5
                                font.family: root.fontFam
                                font.pixelSize: Style.font.body
                            }
                            Text {
                                visible: !root.stateData || !root.stateData.ok
                                anchors.horizontalCenter: parent.horizontalCenter
                                text: "Bridge not connected — check signal-cli daemon"
                                color: Color.urgent
                                font.family: root.fontFam
                                font.pixelSize: Style.font.caption
                            }
                        }
                    }

                    // ---------- divider ----------
                    Rectangle {
                        visible: root.viewing
                        Layout.preferredWidth: 1
                        Layout.preferredHeight: bodyRow.height
                        color: Util.alpha(root.fg, 0.12)
                    }

                    // ---------- right: chat ----------
                    ColumnLayout {
                        visible: root.viewing
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        spacing: 0

                        // messages
                        ListView {
                            id: msgList
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.minimumHeight: Style.space(80)
                            clip: true
                            topMargin: Style.space(4)
                            spacing: Style.space(2)
                            model: root.selectedConversation ? root.selectedConversation.history : []

                            delegate: Item {
                                id: msgRow
                                width: msgList.width
                                height: Math.max(Style.space(28), msgColumn.height + Style.space(10))
                                required property int index
                                required property var modelData

                                readonly property real textMaxWidth: msgList.width - Style.space(96) - Style.space(20)

                                Rectangle {
                                    anchors.left: modelData.out ? parent.right : parent.left
                                    anchors.right: modelData.out ? parent.right : undefined
                                    anchors.leftMargin: Style.space(24)
                                    anchors.rightMargin: Style.space(24)
                                    width: msgColumn.width + Style.space(20)
                                    height: msgColumn.height + Style.space(10)
                                    radius: Style.cornerRadius
                                    color: modelData.out
                                         ? Qt.rgba(0.35, 0.55, 1.0, 0.2)
                                         : Qt.rgba(1, 1, 1, 0.08)

                                    Column {
                                        id: msgColumn
                                        anchors.left: parent.left
                                        anchors.top: parent.top
                                        anchors.leftMargin: Style.space(10)
                                        anchors.rightMargin: Style.space(10)
                                        anchors.topMargin: Style.space(6)
                                        anchors.bottomMargin: Style.space(4)
                                        spacing: Style.space(1)

                                        width: Math.max(msgText.width,
                                                        senderText.visible ? senderText.width : 0)

                                        Text {
                                            id: senderText
                                            visible: !modelData.out
                                                     && root.selectedConversation
                                                     && root.selectedConversation.kind === "group"
                                                     && !!modelData.sender
                                            width: Math.min(implicitWidth, msgRow.textMaxWidth)
                                            text: modelData.sender || ""
                                            color: root.fg
                                            opacity: 0.65
                                            font.family: root.fontFam
                                            font.pixelSize: Style.font.caption
                                            font.bold: true
                                        }
                                        Text {
                                            id: msgText
                                            width: Math.min(implicitWidth, msgRow.textMaxWidth)
                                            text: modelData.text
                                            color: root.fg
                                            font.family: root.fontFam
                                            font.pixelSize: Style.font.body
                                            wrapMode: Text.WordWrap
                                        }
                                    }
                                }
                            }
                        }

                        // send status
                        Text {
                            visible: root.sendError !== ""
                            Layout.fillWidth: true
                            Layout.leftMargin: Style.space(12)
                            text: root.sendError
                            color: Color.urgent
                            font.family: root.fontFam
                            font.pixelSize: Style.font.caption
                            Timer {
                                interval: 4000
                                onTriggered: root.sendError = ""
                            }
                        }

                        // composer
                        RowLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: Style.space(12)
                            Layout.rightMargin: Style.space(12)
                            Layout.bottomMargin: Style.space(12)
                            Layout.topMargin: Style.space(6)
                            spacing: Style.space(6)

                            TextField {
                                id: composerField
                                Layout.fillWidth: true
                                placeholderText: "Type a message…"
                                color: root.fg
                                font.family: root.fontFam
                                font.pixelSize: Style.font.body
                                background: Rectangle {
                                    radius: Style.cornerRadius
                                    color: Util.alpha(root.fg, 0.06)
                                }
                                onTextChanged: root.composerText = text
                                onAccepted: root.sendMessage()
                            }
                            Text {
                                text: root.sending ? "…" : "Send"
                                color: root.fg
                                opacity: (!root.sending && root.composerText.trim().length > 0) ? 1 : 0.35
                                font.family: root.fontFam
                                font.pixelSize: Style.font.body
                                font.bold: true
                                MouseArea {
                                    anchors.fill: parent
                                    anchors.margins: -Style.space(6)
                                    cursorShape: Qt.PointingHandCursor
                                    enabled: !root.sending && root.composerText.trim().length > 0
                                    onClicked: root.sendMessage()
                                }
                            }
                        }
                    }
                }
            } // end Column contentCol
        } // end PanelKeyCatcher
    } // end KeyboardPanel
}
