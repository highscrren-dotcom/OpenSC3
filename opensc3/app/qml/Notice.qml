import QtQuick

// Message card laid over the panel when the window cannot show live SC3 state.
Item {
    id: notice
    required property Tokens theme
    property string title: ""
    property string text: ""
    property string iconPath: Icons.usbPlug
    property color tone: theme.warn
    property bool closable: false
    property string closeLabel: "Закрыть"
    property bool showAction: false
    property string actionText: ""
    property bool actionEnabled: true
    signal closeClicked()
    signal actionClicked()
    readonly property real ts: theme.uiTextSize

    implicitWidth: 460
    implicitHeight: box.height

    // Swallow clicks, hover, and wheel so nothing bleeds through to the dimmed panel behind the notice.
    MouseArea {
        anchors.fill: box
        hoverEnabled: true
        acceptedButtons: Qt.AllButtons
        onWheel: wheel => wheel.accepted = true
    }

    Shadow {
        anchors.fill: box
        theme: notice.theme
        radius: box.radius
        offsetY: 12
        blur: 36
        color: "#b0000000"
    }
    Rectangle {
        id: box
        width: parent.width
        height: content.implicitHeight + 44
        radius: notice.theme.uiRadius + 4
        color: notice.theme.menuBg
        border.width: 1
        border.color: notice.theme.menuBorder

        Rectangle {   // tone stripe on the left
            x: 1
            y: box.radius
            width: 3
            height: box.height - 2 * box.radius
            color: notice.tone
        }

        Rectangle {
            id: closeBtn
            objectName: "noticeCloseBtn"
            visible: notice.closable
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.topMargin: 10
            anchors.rightMargin: 10
            width: 26
            height: 26
            radius: 4
            color: closeArea.containsMouse || closeBtn.activeFocus ? notice.theme.menuHover : "transparent"
            border.width: closeBtn.activeFocus ? 1 : 0
            border.color: notice.theme.accent
            activeFocusOnTab: notice.closable
            Accessible.role: Accessible.Button
            Accessible.name: notice.closeLabel
            Keys.onReturnPressed: event => { notice.closeClicked(); event.accepted = true; }
            Keys.onSpacePressed: event => { notice.closeClicked(); event.accepted = true; }
            Text {
                anchors.centerIn: parent
                text: "×"
                color: notice.theme.menuDim
                font.family: notice.theme.fontUi
                font.pixelSize: notice.ts + 3
            }
            MouseArea {
                id: closeArea
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: notice.closeClicked()
            }
        }

        Row {
            id: content
            x: 26
            y: 22
            spacing: 18
            Rectangle {
                width: 44
                height: 44
                radius: 22
                color: Qt.alpha(notice.tone, 0.14)
                Glyph {
                    anchors.centerIn: parent
                    size: 24
                    stroke: 1.8
                    color: notice.tone
                    strokePath: notice.iconPath
                }
            }
            Column {
                spacing: 7
                width: notice.width - 26 - 44 - 18 - (notice.closable ? 44 : 26)
                Text {
                    width: parent.width
                    text: notice.title
                    wrapMode: Text.WordWrap
                    color: notice.theme.menuText
                    font.family: notice.theme.fontUi
                    font.pixelSize: notice.ts + 4
                    font.bold: true
                }
                Text {
                    width: parent.width
                    text: notice.text
                    wrapMode: Text.WordWrap
                    lineHeight: 1.15
                    color: notice.theme.menuDim
                    font.family: notice.theme.fontUi
                    font.pixelSize: notice.ts
                }
                Rectangle {
                    id: actionBtn
                    objectName: "noticeActionBtn"
                    visible: notice.showAction && notice.actionText !== ""
                    width: actionLbl.implicitWidth + 22
                    height: 28
                    radius: notice.theme.uiRadius === 0 ? 0 : 5
                    opacity: notice.actionEnabled ? 1 : 0.45
                    color: Qt.alpha(notice.theme.accent, actionArea.containsMouse && notice.actionEnabled ? 0.28 : 0.16)
                    border.width: 1
                    border.color: notice.theme.accent
                    activeFocusOnTab: visible && notice.actionEnabled
                    Accessible.role: Accessible.Button
                    Accessible.name: notice.actionText
                    Keys.onReturnPressed: event => {
                        if (notice.actionEnabled) notice.actionClicked();
                        event.accepted = true;
                    }
                    Keys.onSpacePressed: event => {
                        if (notice.actionEnabled) notice.actionClicked();
                        event.accepted = true;
                    }
                    Text {
                        id: actionLbl
                        anchors.centerIn: parent
                        text: notice.actionText
                        color: notice.theme.accent
                        font.family: notice.theme.fontUi
                        font.pixelSize: notice.ts - 1
                        font.bold: true
                    }
                    MouseArea {
                        id: actionArea
                        anchors.fill: parent
                        enabled: notice.actionEnabled
                        hoverEnabled: true
                        cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                        onClicked: notice.actionClicked()
                    }
                }
            }
        }
    }
}
