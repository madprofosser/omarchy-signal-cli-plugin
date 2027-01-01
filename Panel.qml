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
    // Identity of the selected conversation. IDs remain stable across
    // filtering and bridge re-sorts; indexes do not.
    property string selectedConvId: ""
    property bool viewing: false
    property string filterText: ""
    // Conversation-payload fingerprint: the bridge bumps "updated" on every
    // heartbeat flush; comparing the conversations array instead of raw bytes
    // stops byte-identical refreshes from rebuilding the ListViews (which
    // silently resets the chat's scroll position to the top).
    property string lastConvsJson: ""

    // --- send state ---
    property bool sending: false
    property string sendError: ""
    property string composerText: ""
    property string pendingSendText: ""

    // Bridge state snapshot (plain property — stateFile.text() is a method
    // call and has no property dependencies, so a binding on it never re-evaluates).
    property var stateData: null

    // --- computed ---
    readonly property string fontFam: bar ? bar.fontFamily : "sans-serif"

    readonly property int unreadTotal: Model.unreadTotal(conversations)

    readonly property color fg: bar ? bar.foreground : Color.foreground

    // Open/switch a conversation → land at its newest message.
    onSelectedConvIdChanged: if (viewing) msgList.scrollToEndSoon()

    // Identity-based lookup into the (unfiltered) list: a new message bumps
    // a conversation up the timestamp sort; the chat must not swap contents.
    readonly property var selectedConversation: {
        if (selectedConvId === "") return null
        var convs = root.conversations
        for (var i = 0; i < convs.length; i++)
            if (root.convId(convs[i]) === selectedConvId)
                return convs[i]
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
        root.viewing = false
        root.controller.show()
        stateFile.reload()
    }

    function openFromHotkey() {
        openedFromHotkey = true
        root.viewing = false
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
        var selectedId = root.convId(convs[index])
        root.selectedConvId = selectedId
        root.viewing = true
        root.filterText = ""
        // mark read via bridge
        readProc.running = false
        readProc.command = [
            "omarchy-signal", "read", selectedId
        ]
        readProc.running = true
    }

    function activateSelectedConversation() {
        var convs = root.filteredConversations
        if (convs.length === 0) return
        var index = 0
        for (var i = 0; i < convs.length; i++) {
            if (root.convId(convs[i]) === root.selectedConvId) {
                index = i
                break
            }
        }
        root.selectConversation(index)
    }

    // Esc semantics: chat → list → closed. Not a one-way street.
    function goBack() {
        if (root.viewing) {
            root.viewing = false
            keyCatcher.forceActiveFocus()
        } else {
            root.close()
        }
    }

    function sendMessage() {
        var conv = root.selectedConversation
        var text = root.composerText.trim()
        if (!conv || !text || root.sending) return
        // Keep the composer text until the send actually succeeded —
        // a failed message should not cost the user their typing.
        root.pendingSendText = text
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
            root.stateData = d
            var convsJson = JSON.stringify(d.conversations || null)
            if (convsJson === root.lastConvsJson) return
            root.lastConvsJson = convsJson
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
                // Success: clear the composer unless the user already
                // started typing the next message.
                if (root.composerText.trim() === root.pendingSendText)
                    root.composerText = ""
                root.pendingSendText = ""
                root.loadState()
            } else {
                root.sendError = "Send failed (exit " + code + ")"
            }
        }
    }

    // Auto-dismiss the send error after 4 s.
    onSendErrorChanged: if (root.sendError !== "") sendErrorTimer.restart()

    // ------------------------------------------------ IPC

    // Mark every conversation as read. Plain root function: IpcHandler
    // methods are engine-side IPC entry points and NOT callable from QML
    // (live log: "Property 'clearAll' of object Quickshell.Io/IpcHandler
    // is not a function"). Both callers below delegate to this one.
    function clearAll() {
        readProc.running = false
        readProc.command = ["omarchy-signal", "read-all"]
        readProc.running = true
    }

    IpcHandler {
        target: "signal-cli"

        function open() { root.openFromHotkey() }
        function close() { root.close() }
        function toggle() { root.toggle() }
        function refresh() { root.loadState() }
        function clearAll() { root.clearAll() }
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
                    // scroll messages (clamp to the scrollable range, not
                    // contentHeight — that would overscroll into the void)
                    if (dy > 0) msgList.contentY = Math.min(
                        msgList.contentY + Style.space(48),
                        Math.max(0, msgList.contentHeight - msgList.height))
                    else if (dy < 0) msgList.contentY = Math.max(
                        0, msgList.contentY - Style.space(48))
                    return
                }
                var convs = root.filteredConversations
                if (convs.length === 0 || dy === 0) return
                var index = -1
                for (var i = 0; i < convs.length; i++) {
                    if (root.convId(convs[i]) === root.selectedConvId) {
                        index = i
                        break
                    }
                }
                if (dy > 0)
                    index = Math.min(index + 1, convs.length - 1)
                else
                    index = Math.max(0, index - 1)
                root.selectedConvId = root.convId(convs[index])
            }

            onActivateRequested: {
                if (!root.viewing) root.activateSelectedConversation()
            }

            onReturnRequested: {
                if (root.viewing) root.sendMessage()
                else root.activateSelectedConversation()
            }

            onCloseRequested: root.goBack()

            // Backspace must be able to shorten the filter — otherwise the
            // "full keyboard operability" claim is a lie.
            onDeleteRequested: {
                if (!root.viewing && root.filterText.length > 0)
                    root.filterText = root.filterText.slice(0, -1)
            }

            onTabRequested: function (direction) {
                if (root.viewing && direction > 0)
                    composerField.forceActiveFocus()
                else
                    keyCatcher.forceActiveFocus()
            }

            onTextKey: function (ch) {
                // Write through the model properties — the text fields mirror
                // them via bindings; poking .text directly would break them.
                if (root.viewing) {
                    composerField.forceActiveFocus()
                    root.composerText += ch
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
                            // Model is source of truth; the field mirrors it.
                            // Typing via onTextKey (list focused) stays visible.
                            text: root.filterText
                            onTextChanged: root.filterText = text
                            Keys.onPressed: function (ev) {
                                if (ev.key === Qt.Key_Escape) {
                                    root.filterText = ""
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
                            onClicked: root.clearAll()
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
                                    visible: root.convId(modelData) === root.selectedConvId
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
                            model: (root.selectedConversation && root.selectedConversation.history) || []

                            // Scroll-to-end must be deferred to the point where
                            // delegates exist: positionViewAtEnd() (even via
                            // callLater) runs against contentHeight == 0 before
                            // population and silently misses. The pendingToEnd
                            // flag lands the scroll on the contentHeight update
                            // that population triggers.
                            property bool pendingToEnd: false
                            function scrollToEndSoon() {
                                pendingToEnd = true
                                Qt.callLater(function () {
                                    msgList.positionViewAtEnd()
                                })
                            }

                            onVisibleChanged: if (visible) scrollToEndSoon()
                            onContentHeightChanged: if (pendingToEnd) {
                                positionViewAtEnd()
                                pendingToEnd = false
                            }
                            onCountChanged: {
                                // Follow new arrivals only when already near
                                // the bottom, so reading history isn't interrupted.
                                if (visible && !pendingToEnd
                                        && contentY >= contentHeight - height - Style.space(80))
                                    Qt.callLater(positionViewAtEnd)
                            }

                            delegate: Item {
                                id: msgRow
                                width: msgList.width
                                height: Math.max(Style.space(28), msgColumn.height + Style.space(10))
                                required property int index
                                required property var modelData

                                readonly property real textMaxWidth: msgList.width - Style.space(96) - Style.space(20)

                                Rectangle {
                                    // Anchor ONE side only: setting both
                                    // anchors.left AND anchors.right makes the
                                    // anchors override width (negative extent
                                    // here) → outgoing bubbles were 0-width,
                                    // i.e. own messages rendered invisible.
                                    anchors.left: modelData.out ? undefined : parent.left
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

                        // send status (cleared by sendErrorTimer via root)
                        Timer {
                            id: sendErrorTimer
                            interval: 4000
                            onTriggered: root.sendError = ""
                        }
                        Text {
                            visible: root.sendError !== ""
                            Layout.fillWidth: true
                            Layout.leftMargin: Style.space(12)
                            text: root.sendError
                            color: Color.urgent
                            font.family: root.fontFam
                            font.pixelSize: Style.font.caption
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
                                // Model is source of truth; clearing
                                // root.composerText clears the field.
                                text: root.composerText
                                onTextChanged: root.composerText = text
                                onAccepted: root.sendMessage()
                                Keys.onPressed: function (ev) {
                                    // keyCatcher is blocked while this field
                                    // has focus — handle Esc here.
                                    if (ev.key === Qt.Key_Escape) {
                                        root.goBack()
                                        ev.accepted = true
                                    }
                                }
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
