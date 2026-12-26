import QtQuick
import QtQuick.Window

// The app window. Its content (Sc3Window) is laid out at the design width and scaled to the
// window width, so the panel keeps its proportions at any size; when a drawer makes it taller
// than the window, it scrolls. main.py passes the backend in as `sc3`, shows the window and
// decides what closing does: hide to the tray (closeToTray) or quit.
Window {
    id: win
    required property QtObject sc3
    property bool closeToTray: false
    property bool trayAvailable: false
    property alias section: content.section
    property alias software: content.software
    property alias animations: content.animations
    property alias forcedTip: content.forcedTip        // --screenshot --tip
    property alias settingsOpen: content.settingsOpen  // --screenshot --tip settings
    property alias profileOpen: content.profileOpen    // --screenshot --tip profiles
    property alias profileManagerOpen: content.profileManagerOpen
    property alias settingsDialogOpen: content.settingsDialogOpen
    property alias focusSaveProfile: content.focusSaveProfile
    readonly property real designWidth: content.width
    readonly property real zoom: width / content.width
    readonly property real fullHeight: header.height + (driftBanner.visible ? driftBanner.height : 0) + content.height * zoom

    function t(k, fb) {
        void(win.sc3.lang);
        const s = win.sc3 && win.sc3.tr ? win.sc3.tr(k) : k;
        return (!s || s === k) && fb !== undefined ? fb : s;
    }

    function _textInputFocused() {
        var it = activeFocusItem;
        return !!(it && (it instanceof TextInput || it instanceof TextEdit));
    }

    title: "OpenSC3"
    color: "#101010"
    minimumWidth: 600
    minimumHeight: 360
    width: 1200
    height: 900

    // Initial size computed once from the collapsed panel so opening a drawer never shrinks or zooms the window.
    Component.onCompleted: {
        const collapsedH = header.implicitHeight + content.collapsedHeight;
        const fitZoom = Math.min(1, (Screen.desktopAvailableHeight - 80) / collapsedH,
                                 Screen.desktopAvailableWidth * 0.92 / content.width);
        const z = Math.max(0.5, fitZoom);
        win.width = Math.round(content.width * z);
        win.height = Math.round(collapsedH * z);
    }

    onClosing: close => {
        const cfgClose = !(win.sc3 && win.sc3.config && win.sc3.config.ui && win.sc3.config.ui.close_to_tray === false);
        if (win.closeToTray || (win.trayAvailable && cfgClose)) {
            close.accepted = false;
            win.hide();
        } else {
            Qt.quit();
        }
    }

    Flickable {
        id: flick
        anchors.top: driftBanner.visible ? driftBanner.bottom : header.bottom
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        contentWidth: width
        contentHeight: content.height * win.zoom
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height + 1
        clip: true

        Sc3Window {
            id: content
            sc3: win.sc3
            showHeader: false
            hoistDialogs: true
            transformOrigin: Item.TopLeft
            scale: win.zoom
        }
    }

    // Dismissible drift banner pinned right below Header.
    Rectangle {
        id: driftBanner
        objectName: "driftBanner"
        z: 4
        y: header.height
        width: win.width
        height: 40
        visible: win.sc3.drift === true
        color: Qt.alpha(content.theme.accent, 0.16)
        readonly property string driftProf: String(win.sc3.driftProfile || "")
        readonly property bool canRestore: driftProf !== "" && win.sc3.connected && !win.sc3.frozen && (win.sc3.writeTier || "off") !== "off"
        Rectangle {
            anchors.bottom: parent.bottom
            width: parent.width
            height: 1
            color: Qt.alpha(content.theme.accent, 0.55)
        }
        Text {
            x: 24
            anchors.verticalCenter: parent.verticalCenter
            text: win.t("drift.banner", "Кнопка корпуса изменила DSP")
                + (driftBanner.driftProf !== "" ? " (" + driftBanner.driftProf + ")" : "")
            color: content.theme.headerText
            font.family: content.theme.fontUi
            font.pixelSize: content.theme.uiTextSize
            font.bold: true
        }
        Row {
            anchors.right: parent.right
            anchors.rightMargin: 24
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            Rectangle {
                id: driftRestoreBtn
                objectName: "driftRestoreBtn"
                visible: driftBanner.driftProf !== ""
                width: driftRestoreTxt.implicitWidth + 20
                height: 26
                radius: content.theme.uiRadius === 0 ? 0 : 4
                opacity: driftBanner.canRestore ? 1 : 0.45
                color: Qt.alpha(content.theme.accent, driftRestoreArea.containsMouse && driftBanner.canRestore ? 0.32 : 0.2)
                border.width: 1
                border.color: content.theme.accent
                activeFocusOnTab: visible && driftBanner.canRestore
                Accessible.role: Accessible.Button
                Accessible.name: driftRestoreTxt.text
                Keys.onReturnPressed: event => {
                    if (driftBanner.canRestore && win.sc3.applyProfile) win.sc3.applyProfile(driftBanner.driftProf);
                    event.accepted = true;
                }
                Keys.onSpacePressed: event => {
                    if (driftBanner.canRestore && win.sc3.applyProfile) win.sc3.applyProfile(driftBanner.driftProf);
                    event.accepted = true;
                }
                Text {
                    id: driftRestoreTxt
                    anchors.centerIn: parent
                    text: win.t("drift.restore", "Вернуть {profile}").replace("{profile}", driftBanner.driftProf)
                    color: content.theme.accent
                    font.family: content.theme.fontUi
                    font.pixelSize: content.theme.uiTextSize - 1
                    font.bold: true
                }
                MouseArea {
                    id: driftRestoreArea
                    anchors.fill: parent
                    enabled: driftBanner.canRestore
                    hoverEnabled: true
                    cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: if (win.sc3.applyProfile) win.sc3.applyProfile(driftBanner.driftProf)
                }
            }
            Rectangle {
                id: driftDismissBtn
                objectName: "driftDismissBtn"
                width: driftDismissTxt.implicitWidth + 20
                height: 26
                radius: content.theme.uiRadius === 0 ? 0 : 4
                color: driftDismissArea.containsMouse || driftDismissBtn.activeFocus ? content.theme.menuHover : content.theme.headerChip
                border.width: 1
                border.color: driftDismissBtn.activeFocus ? content.theme.accent : content.theme.menuBorder
                activeFocusOnTab: visible
                Accessible.role: Accessible.Button
                Accessible.name: driftDismissTxt.text
                Keys.onReturnPressed: event => { if (win.sc3.dismissDrift) win.sc3.dismissDrift(); event.accepted = true; }
                Keys.onSpacePressed: event => { if (win.sc3.dismissDrift) win.sc3.dismissDrift(); event.accepted = true; }
                Text {
                    id: driftDismissTxt
                    anchors.centerIn: parent
                    text: win.t("drift.dismiss", "Скрыть")
                    color: content.theme.headerText
                    font.family: content.theme.fontUi
                    font.pixelSize: content.theme.uiTextSize - 1
                }
                MouseArea {
                    id: driftDismissArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: if (win.sc3.dismissDrift) win.sc3.dismissDrift()
                }
            }
        }
    }

    // A click anywhere below the pinned header closes the open menu.
    MouseArea {
        z: 4
        anchors.fill: parent
        visible: content.profileOpen || content.settingsOpen
        onClicked: {
            content.profileOpen = false;
            content.settingsOpen = false;
        }
    }

    // Header stays pinned above the scrollable panel.
    Header {
        id: header
        z: 5
        width: win.width
        height: implicitHeight
        theme: content.theme
        sc3: win.sc3
        profileOpen: content.profileOpen
        profileHover: content.forcedProfileHover
        settingsOpen: content.settingsOpen
        onProfileClicked: {
            content.settingsOpen = false;
            content.profileOpen = !content.profileOpen;
        }
        onSettingsClicked: {
            content.profileOpen = false;
            content.settingsOpen = !content.settingsOpen;
        }
        onOpenProfileManager: {
            content.profileOpen = false;
            content.settingsOpen = false;
            content.settingsDialogOpen = false;
            content.focusSaveProfile = false;
            content.profileManagerOpen = true;
        }
        onOpenSaveProfile: {
            content.profileOpen = false;
            content.settingsOpen = false;
            content.settingsDialogOpen = false;
            content.focusSaveProfile = true;
            content.profileManagerOpen = true;
        }
        onOpenSettingsDialog: {
            content.profileOpen = false;
            content.settingsOpen = false;
            content.profileManagerOpen = false;
            content.settingsDialogOpen = true;
        }
        onRefreshClicked: win.sc3.refresh()
    }

    // Modal dialogs hoisted to Window root (z: 10, unscaled, unclipped above Header and drawers).
    ProfileManagerDialog {
        id: profileManagerDialog
        objectName: "profileManagerDialog"
        z: 10
        anchors.fill: parent
        visible: content.profileManagerOpen
        theme: content.theme
        sc3: win.sc3
        focusSaveProfile: content.focusSaveProfile
        onCloseRequested: {
            content.profileManagerOpen = false;
            content.focusSaveProfile = false;
        }
    }

    SettingsDialog {
        id: settingsDialog
        objectName: "settingsDialog"
        z: 10
        anchors.fill: parent
        visible: content.settingsDialogOpen
        theme: content.theme
        sc3: win.sc3
        onCloseRequested: content.settingsDialogOpen = false
    }

    // A drawer coming out pulls the view along so it is seen whole; a closing one gives the room back.
    Connections {
        target: content
        function onHeightChanged() {
            const bottom = Math.max(0, flick.contentHeight - flick.height);
            flick.contentY = content.section !== "" ? bottom : Math.min(flick.contentY, bottom);
        }
    }

    Shortcut {
        sequence: "F5"
        onActivated: win.sc3.refresh()
    }
    Shortcut {
        sequence: "Ctrl+R"
        enabled: !win._textInputFocused()
        onActivated: win.sc3.refresh()
    }
    Shortcut {
        sequence: "Ctrl+M"
        enabled: !win._textInputFocused()
        onActivated: if (win.sc3 && win.sc3.toggleMicMute) win.sc3.toggleMicMute()
    }
    Shortcut {
        sequence: "Ctrl+B"
        enabled: !win._textInputFocused()
        onActivated: if (win.sc3 && win.sc3.abToggle) win.sc3.abToggle()
    }
    Shortcut {
        sequence: "Ctrl+Z"
        enabled: !win._textInputFocused()
        onActivated: if (win.sc3 && win.sc3.applyProfile) win.sc3.applyProfile("undo")
    }
    Shortcut {
        sequence: "Ctrl+,"
        onActivated: {
            content.profileOpen = false;
            content.settingsOpen = false;
            content.profileManagerOpen = false;
            content.settingsDialogOpen = !content.settingsDialogOpen;
        }
    }
    Shortcut {
        sequence: "Ctrl+P"
        onActivated: {
            content.profileOpen = false;
            content.settingsOpen = false;
            content.settingsDialogOpen = false;
            content.focusSaveProfile = false;
            content.profileManagerOpen = !content.profileManagerOpen;
        }
    }
    Shortcut { sequence: "Alt+1"; onActivated: content.section = content.section === "mic" ? "" : "mic" }
    Shortcut { sequence: "Alt+2"; onActivated: content.section = content.section === "voice" ? "" : "voice" }
    Shortcut { sequence: "Alt+3"; onActivated: content.section = content.section === "electric" ? "" : "electric" }
    Shortcut { sequence: "Alt+4"; onActivated: content.section = content.section === "routing" ? "" : "routing" }
    Shortcut {
        sequence: "Ctrl+W"
        onActivated: win.close()
    }
    Shortcut {
        sequence: "Ctrl+Q"
        onActivated: Qt.quit()
    }
    Shortcut {
        sequence: "Esc"
        onActivated: {
            if (win.sc3 && win.sc3.writeTitle && win.sc3.writeTitle !== "" && win.sc3.stopWrite) {
                win.sc3.stopWrite();
            } else if (content.profileManagerOpen || content.settingsDialogOpen) {
                content.profileManagerOpen = false;
                content.settingsDialogOpen = false;
            } else if (content.profileOpen || content.settingsOpen) {
                content.profileOpen = false;
                content.settingsOpen = false;
            } else {
                content.section = "";
            }
        }
    }
}
