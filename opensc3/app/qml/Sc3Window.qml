import QtQuick

// Everything inside the app window: header, the SC3 panel, the trim strip under it and the
// section drawer that slides out from under the strip. One copy for the app (Main.qml, with
// the live backend) and the mock-ups (design/panel/scenes/Window.qml, with DemoState).
// Laid out at a fixed logical width; Main.qml scales it to the window.
Rectangle {
    id: win
    required property QtObject sc3     // Backend (app) or DemoState (mock-ups): same shape
    property bool software: false      // force the flat look (Qt's software scene graph)
    property bool animations: true     // off for still mock-ups
    property string section: ""        // "mic" | "voice" | "electric" | "routing": drawer open
    property string forcedTip: ""      // mock-ups: tooltip shown without hover
    property string forcedFocus: ""    // mock-ups: element drawn with keyboard focus
    property bool profileOpen: false
    property bool settingsOpen: false    // the header gear's menu (write fuse)
    property bool profileManagerOpen: false
    property bool settingsDialogOpen: false
    property bool focusSaveProfile: false
    property bool hoistDialogs: false    // true when Main.qml hoists modal dialogs above Header/zoom
    property int forcedProfileHover: -1  // mock-ups: profile menu row drawn as hovered
    property bool showHeader: true       // false when Main.qml pins Header outside Flickable
    readonly property Tokens theme: tokens

    onProfileManagerOpenChanged: {
        if (profileManagerOpen) {
            profileOpen = false;
            settingsOpen = false;
            settingsDialogOpen = false;
        } else {
            focusSaveProfile = false;
        }
    }
    onSettingsDialogOpenChanged: {
        if (settingsDialogOpen) {
            profileOpen = false;
            settingsOpen = false;
            profileManagerOpen = false;
        }
    }

    readonly property bool driftShown: win.showHeader && win.sc3.drift === true
    readonly property real driftOffset: driftShown ? 40 : 0
    readonly property string noteText: String(win.sc3.acpNote || "")
    readonly property bool stickyUndoNote: win.sc3.link === "connected"
        && (noteText.indexOf("вернуть после эфира") >= 0
            || noteText.toLowerCase().indexOf("sc3 undo") >= 0)

    // Section whose drawer is on screen: kept while the drawer slides back in.
    property string lastSection: ""
    onSectionChanged: if (section !== "") lastSection = section
    Component.onCompleted: if (section !== "") lastSection = section
    readonly property string shownSection: section !== "" ? section : drawerShown > 0 ? lastSection : ""

    // 0 = drawer hidden under the strip, 1 = fully out (brief #9: smooth, no sound).
    property real drawerShown: section !== "" ? 1 : 0
    Behavior on drawerShown {
        enabled: tokens.animations
        NumberAnimation { duration: 320; easing.type: Easing.OutCubic }
    }

    Tokens {
        id: tokens
        effects: !win.software && win.GraphicsInfo.api !== GraphicsInfo.Software
        animations: win.animations
    }

    readonly property real margin: 40
    readonly property real stripBottom: strip.y + strip.height
    readonly property real collapsedHeight: stripBottom + 40
    readonly property real drawerBottom: drawerSlot.y + drawer.yOpen + (drawer.item ? drawer.item.height : 0)
    width: 1200
    height: collapsedHeight + (drawerBottom - stripBottom) * drawerShown

    gradient: Gradient {
        GradientStop { position: 0.0; color: tokens.windowTop }
        GradientStop { position: 1.0; color: tokens.windowBottom }
    }

    // Drawer first: it slides out from under the strip. The slot clips only what would show
    // above the strip; its sides and bottom leave room for the drawer's shadow.
    Item {
        id: drawerSlot
        readonly property real pad: 70                   // room for the shadow
        x: strip.x - pad
        y: strip.y + strip.height / 2
        width: strip.width + 2 * pad
        height: (drawer.item ? drawer.item.height : 0) + pad
        clip: win.drawerShown < 1
        visible: win.drawerShown > 0

        Loader {
            id: drawer
            x: drawerSlot.pad
            // Fully out, the top `tuck` px of the drawer stay under the strip (Drawer.qml).
            readonly property real yOpen: strip.height / 2 - 22
            y: yOpen - (item ? item.height : 0) * (1 - win.drawerShown)
            width: strip.width
            active: win.shownSection !== ""
            sourceComponent: win.shownSection === "mic" ? micDrawer
                           : win.shownSection === "voice" ? voiceDrawer
                           : win.shownSection === "routing" ? routingDrawer
                           : electricDrawer
        }
    }
    Component {
        id: micDrawer
        MicDrawer {
            theme: tokens
            sc3: win.sc3
            notchX: panel.fx(0.294) - 22
            notchW: panel.fx(0.119)
            onCollapse: win.section = ""
        }
    }
    Component {
        id: voiceDrawer
        VoiceDrawer {
            theme: tokens
            sc3: win.sc3
            notchX: panel.fx(0.8715) - 22
            notchW: panel.fx(0.17)
            onCollapse: win.section = ""
        }
    }
    Component {
        id: electricDrawer
        ElectricDrawer {
            theme: tokens
            sc3: win.sc3
            notchX: panel.fx(0.1275) - 22
            notchW: panel.fx(0.195)
            onCollapse: win.section = ""
        }
    }
    Component {
        id: routingDrawer
        RoutingDrawer {
            theme: tokens
            sc3: win.sc3
            notchX: strip.width - 42
            notchW: 60
            onCollapse: win.section = ""
        }
    }

    TrimStrip {
        id: strip
        z: 1   // its tooltips rise over the panel's bottom edge
        theme: tokens
        sc3: win.sc3
        forcedTip: win.forcedTip
        routingOpen: win.section === "routing"
        panelW: panel.width
        panelX: 22
        x: panel.x + 22
        width: panel.width - 44
        y: panel.y + panel.height + 12
        onRoutingClicked: win.section = win.section === "routing" ? "" : "routing"
    }

    Sc3Panel {
        id: panel
        theme: tokens
        sc3: win.sc3
        section: win.section
        forcedTip: win.forcedTip
        forcedFocus: win.forcedFocus
        x: win.margin
        y: (win.showHeader ? tokens.headerHeight : 0) + win.driftOffset + 28
        width: win.width - 2 * win.margin
        opacity: win.sc3.connected ? 1 : 0.4
        enabled: win.sc3.connected
        onSectionClicked: name => win.section = win.section === name ? "" : name
        onMicMuteClicked: win.sc3.toggleMicMute()
    }

    function t(k, fb) {
        void(win.sc3.lang);
        const s = win.sc3 && win.sc3.tr ? win.sc3.tr(k) : k;
        return (!s || s === k) && fb !== undefined ? fb : s;
    }

    // Why the panel cannot show live SC3 state (the panel is dimmed under it).
    readonly property var notices: ({
        "disconnected": {
            title: t("notice.disconnected.title", "SC3 отключён — голоса в эфире нет"),
            text: t("notice.disconnected.text", "Проверьте кабель USB-C.")
        },
        "no_access": {
            title: t("notice.no_access.title", "Нет прав на USB-узел SC3"),
            text: t("notice.no_access.text", "Поставьте правило udev и проверьте: sc3 doctor.")
        },
        "foreign": {
            title: t("notice.foreign.title", "Чужая сборка прошивки SC3"),
            text: t("notice.foreign.text", "Подробности: sc3 doctor.")
        },
        "error": {
            title: t("notice.error.title", "SC3 не отвечает на чтения"),
            text: t("notice.error.text", "Нажмите «Обновить» чуть позже или переподключите кабель.")
        }
    })
    Notice {
        readonly property var info: win.notices[win.sc3.link]
        readonly property bool isSticky: info === undefined && win.stickyUndoNote
        readonly property bool writable: (win.sc3.writeTier || "off") !== "off"
        visible: info !== undefined || isSticky
        theme: tokens
        width: 500
        x: panel.x + (panel.width - width) / 2
        y: panel.y + panel.height * 0.42 - height / 2
        closable: isSticky
        closeLabel: win.t("common.close", "Закрыть")
        showAction: isSticky && !!win.sc3.canUndo
        actionText: win.t("profile.undo", "Вернуть как было")
        actionEnabled: win.sc3.connected && !win.sc3.frozen && writable
        title: info ? info.title : (isSticky ? win.t("notice.sticky_undo.title", "Незавершённая запись") : "")
        text: isSticky ? win.noteText
            : !info ? "" : win.sc3.link === "error" && win.noteText !== ""
              ? info.text + win.t("notice.reason", "\nПричина: {reason}").replace("{reason}", win.noteText)
              : info.text
        onCloseClicked: if (win.sc3 && win.sc3.clearNote) win.sc3.clearNote()
        onActionClicked: if (win.sc3 && win.sc3.applyProfile) win.sc3.applyProfile("undo")
    }

    // Dismissible drift banner for standalone Sc3Window (Main.qml pins its own under Header).
    Rectangle {
        id: standaloneDriftBanner
        objectName: win.hoistDialogs ? "" : "driftBanner"
        visible: win.driftShown
        z: 4
        x: 0
        y: tokens.headerHeight
        width: win.width
        height: 40
        color: Qt.alpha(tokens.accent, 0.16)
        border.width: 0
        readonly property string driftProf: String(win.sc3.driftProfile || "")
        readonly property bool canRestore: driftProf !== "" && win.sc3.connected && !win.sc3.frozen && (win.sc3.writeTier || "off") !== "off"
        Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: Qt.alpha(tokens.accent, 0.55) }
        Text {
            x: 24
            anchors.verticalCenter: parent.verticalCenter
            text: win.t("drift.banner", "Кнопка корпуса изменила DSP")
                + (standaloneDriftBanner.driftProf !== "" ? " (" + standaloneDriftBanner.driftProf + ")" : "")
            color: tokens.headerText
            font.family: tokens.fontUi
            font.pixelSize: tokens.uiTextSize
            font.bold: true
        }
        Row {
            anchors.right: parent.right
            anchors.rightMargin: 24
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            Rectangle {
                id: sdRestoreBtn
                objectName: win.hoistDialogs ? "" : "driftRestoreBtn"
                visible: standaloneDriftBanner.driftProf !== ""
                width: sdRestoreTxt.implicitWidth + 20
                height: 26
                radius: tokens.uiRadius === 0 ? 0 : 4
                opacity: standaloneDriftBanner.canRestore ? 1 : 0.45
                color: Qt.alpha(tokens.accent, sdRestoreArea.containsMouse && standaloneDriftBanner.canRestore ? 0.32 : 0.2)
                border.width: 1
                border.color: tokens.accent
                activeFocusOnTab: visible && standaloneDriftBanner.canRestore
                Accessible.role: Accessible.Button
                Accessible.name: sdRestoreTxt.text
                Keys.onReturnPressed: event => {
                    if (standaloneDriftBanner.canRestore && win.sc3.applyProfile) win.sc3.applyProfile(standaloneDriftBanner.driftProf);
                    event.accepted = true;
                }
                Keys.onSpacePressed: event => {
                    if (standaloneDriftBanner.canRestore && win.sc3.applyProfile) win.sc3.applyProfile(standaloneDriftBanner.driftProf);
                    event.accepted = true;
                }
                Text {
                    id: sdRestoreTxt
                    anchors.centerIn: parent
                    text: win.t("drift.restore", "Вернуть {profile}").replace("{profile}", standaloneDriftBanner.driftProf)
                    color: tokens.accent
                    font.family: tokens.fontUi
                    font.pixelSize: tokens.uiTextSize - 1
                    font.bold: true
                }
                MouseArea {
                    id: sdRestoreArea
                    anchors.fill: parent
                    enabled: standaloneDriftBanner.canRestore
                    hoverEnabled: true
                    cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: if (win.sc3.applyProfile) win.sc3.applyProfile(standaloneDriftBanner.driftProf)
                }
            }
            Rectangle {
                id: sdDismissBtn
                objectName: win.hoistDialogs ? "" : "driftDismissBtn"
                width: sdDismissTxt.implicitWidth + 20
                height: 26
                radius: tokens.uiRadius === 0 ? 0 : 4
                color: sdDismissArea.containsMouse || sdDismissBtn.activeFocus ? tokens.menuHover : tokens.headerChip
                border.width: 1
                border.color: sdDismissBtn.activeFocus ? tokens.accent : tokens.menuBorder
                activeFocusOnTab: visible
                Accessible.role: Accessible.Button
                Accessible.name: sdDismissTxt.text
                Keys.onReturnPressed: event => { if (win.sc3.dismissDrift) win.sc3.dismissDrift(); event.accepted = true; }
                Keys.onSpacePressed: event => { if (win.sc3.dismissDrift) win.sc3.dismissDrift(); event.accepted = true; }
                Text {
                    id: sdDismissTxt
                    anchors.centerIn: parent
                    text: win.t("drift.dismiss", "Скрыть")
                    color: tokens.headerText
                    font.family: tokens.fontUi
                    font.pixelSize: tokens.uiTextSize - 1
                }
                MouseArea {
                    id: sdDismissArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: if (win.sc3.dismissDrift) win.sc3.dismissDrift()
                }
            }
        }
    }

    Loader {
        id: headerLoader
        z: 5   // the profile menu hangs over the panel
        active: win.showHeader
        width: parent.width
        height: item ? item.implicitHeight : 0
        sourceComponent: Header {
            theme: tokens
            sc3: win.sc3
            width: headerLoader.width
            profileOpen: win.profileOpen
            profileHover: win.forcedProfileHover
            settingsOpen: win.settingsOpen
            onProfileClicked: {
                win.settingsOpen = false;
                win.profileOpen = !win.profileOpen;
            }
            onSettingsClicked: {
                win.profileOpen = false;
                win.settingsOpen = !win.settingsOpen;
            }
            onRefreshClicked: win.sc3.refresh()
            onOpenProfileManager: {
                win.profileOpen = false;
                win.settingsOpen = false;
                win.settingsDialogOpen = false;
                win.focusSaveProfile = false;
                win.profileManagerOpen = true;
            }
            onOpenSaveProfile: {
                win.profileOpen = false;
                win.settingsOpen = false;
                win.settingsDialogOpen = false;
                win.focusSaveProfile = true;
                win.profileManagerOpen = true;
            }
            onOpenSettingsDialog: {
                win.profileOpen = false;
                win.settingsOpen = false;
                win.profileManagerOpen = false;
                win.settingsDialogOpen = true;
            }
        }
    }

    // A click anywhere else closes the open menu.
    MouseArea {
        z: 4
        anchors.fill: parent
        visible: win.showHeader && (win.profileOpen || win.settingsOpen)
        onClicked: {
            win.profileOpen = false;
            win.settingsOpen = false;
        }
    }

    // Modal dialogs hosted inside Sc3Window when standalone (Main.qml hoists them above Header/zoom).
    Loader {
        z: 10
        anchors.fill: parent
        active: !win.hoistDialogs
        sourceComponent: ProfileManagerDialog {
            objectName: "profileManagerDialog"
            anchors.fill: parent
            visible: win.profileManagerOpen
            theme: tokens
            sc3: win.sc3
            focusSaveProfile: win.focusSaveProfile
            onCloseRequested: {
                win.profileManagerOpen = false;
                win.focusSaveProfile = false;
            }
        }
    }

    Loader {
        z: 10
        anchors.fill: parent
        active: !win.hoistDialogs
        sourceComponent: SettingsDialog {
            objectName: "settingsDialog"
            anchors.fill: parent
            visible: win.settingsDialogOpen
            theme: tokens
            sc3: win.sc3
            onCloseRequested: win.settingsDialogOpen = false
        }
    }

    Keys.onEscapePressed: event => {
        if (win.profileManagerOpen || win.settingsDialogOpen) {
            win.profileManagerOpen = false;
            win.settingsDialogOpen = false;
            event.accepted = true;
        } else if (win.profileOpen || win.settingsOpen) {
            win.profileOpen = false;
            win.settingsOpen = false;
            event.accepted = true;
        } else if (win.section !== "") {
            win.section = "";
            event.accepted = true;
        }
    }
}
