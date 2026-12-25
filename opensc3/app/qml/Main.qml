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
    readonly property real designWidth: content.width
    readonly property real zoom: width / content.width
    readonly property real fullHeight: header.height + content.height * zoom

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
        anchors.top: header.bottom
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
            transformOrigin: Item.TopLeft
            scale: win.zoom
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
            content.profileManagerOpen = true;
        }
        onOpenSettingsDialog: {
            content.profileOpen = false;
            content.settingsOpen = false;
            content.settingsDialogOpen = true;
        }
        onRefreshClicked: win.sc3.refresh()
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
        sequence: "Esc"
        onActivated: {
            if (content.profileManagerOpen || content.settingsDialogOpen) {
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
