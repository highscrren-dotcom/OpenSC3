import QtQuick

// Window quick-settings menu hanging under the header gear:
//   - legacy writeSwitch toggle (kept for tests & quick toggle)
//   - 3-tier selector: off / dsp_safe / dsp_full
//   - quick RU / EN language switcher
//   - "All settings..." button opening SettingsDialog
Item {
    id: menu
    signal openDialog()
    required property Tokens theme
    required property QtObject sc3
    property bool forcedHover: false

    function t(k, fallback) {
        void(menu.sc3.lang);
        const s = menu.sc3 && menu.sc3.tr ? menu.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    readonly property bool on: sc3.writeEnabled
    readonly property string tier: sc3.writeTier || (sc3.writeEnabled ? "dsp_safe" : "off")
    readonly property string lang: sc3.lang || "ru"
    readonly property real ts: theme.uiTextSize

    implicitWidth: 360
    implicitHeight: box.height

    Shadow {
        anchors.fill: box
        theme: menu.theme
        radius: box.radius
        offsetY: 10
        blur: 28
        color: "#a0000000"
    }

    Rectangle {
        id: box
        width: parent.width
        height: list.implicitHeight + 12
        radius: menu.theme.uiRadius + 2
        color: menu.theme.menuBg
        border.width: 1
        border.color: menu.theme.menuBorder

        Column {
            id: list
            x: 6
            y: 6
            width: parent.width - 12
            spacing: 4

            // Master write switch (backward-compatible objectName: "writeSwitch")
            Rectangle {
                id: row
                objectName: "writeSwitch"
                width: list.width
                height: 58
                radius: menu.theme.uiRadius
                color: menu.forcedHover || rowArea.containsMouse || row.activeFocus ? menu.theme.menuHover : "transparent"
                border.width: row.activeFocus ? 1 : 0
                border.color: menu.theme.accent
                activeFocusOnTab: true
                Accessible.role: Accessible.CheckBox
                Accessible.name: menu.t("settings.safety.write_enable", "Разрешить запись в SC3")
                Accessible.checked: menu.on
                Keys.onReturnPressed: event => { menu.sc3.setWriteEnabled(!menu.on); event.accepted = true; }
                Keys.onSpacePressed: event => { menu.sc3.setWriteEnabled(!menu.on); event.accepted = true; }
                MouseArea {
                    id: rowArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: menu.sc3.setWriteEnabled(!menu.on)
                }
                Column {
                    x: 12
                    width: parent.width - 12 - track.width - 24
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 2
                    Text {
                        text: menu.t("settings.safety.write_enable", "Разрешить запись в SC3")
                        color: menu.theme.menuText
                        font.family: menu.theme.fontUi
                        font.pixelSize: menu.ts + 0.5
                        font.bold: menu.on
                    }
                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: menu.t("settings.safety.write_enable_desc", "вне эфира, со сверкой чтением назад")
                        color: menu.theme.menuDim
                        font.family: menu.theme.fontUi
                        font.pixelSize: menu.ts - 1.5
                    }
                }
                Rectangle {
                    id: track
                    anchors.right: parent.right
                    anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    width: 36
                    height: 20
                    radius: menu.theme.uiRadius === 0 ? 0 : height / 2
                    color: menu.on ? menu.theme.accent : menu.theme.knobTrack
                    Behavior on color {
                        enabled: menu.theme.animations
                        ColorAnimation { duration: 160 }
                    }
                    Rectangle {
                        width: 16
                        height: 16
                        radius: menu.theme.uiRadius === 0 ? 0 : 8
                        y: 2
                        x: menu.on ? track.width - width - 2 : 2
                        color: menu.on ? menu.theme.accentDark : menu.theme.menuText
                        Behavior on x {
                            enabled: menu.theme.animations
                            NumberAnimation { duration: 160; easing.type: Easing.OutCubic }
                        }
                    }
                }
            }

            Rectangle { width: list.width; height: 1; color: menu.theme.menuBorder }

            // 3-tier selector
            Column {
                x: 8
                width: list.width - 16
                spacing: 6
                topPadding: 4
                bottomPadding: 4

                Text {
                    text: menu.t("settings.safety.write_tier", "Уровень допуска записи")
                    color: menu.theme.menuDim
                    font.family: menu.theme.fontUi
                    font.pixelSize: menu.ts - 1.5
                }
                Row {
                    width: parent.width
                    spacing: 4
                    readonly property real bw: (width - 8) / 3
                    Repeater {
                        model: [
                            { id: "off", label: menu.t("settings.tier_short.off", "Выкл") },
                            { id: "dsp_safe", label: menu.t("settings.tier_short.dsp_safe", "MIC (безоп.)") },
                            { id: "dsp_full", label: menu.t("settings.tier_short.dsp_full", "Полный DSP") }
                        ]
                        delegate: Rectangle {
                            id: tierBtn
                            required property var modelData
                            readonly property bool sel: menu.tier === modelData.id
                            objectName: "tierBtn-" + modelData.id
                            width: parent.bw
                            height: 28
                            radius: menu.theme.uiRadius === 0 ? 0 : 4
                            color: sel ? Qt.alpha(menu.theme.accent, 0.2)
                                 : tArea.containsMouse || tierBtn.activeFocus ? menu.theme.menuHover : menu.theme.graphBg
                            border.width: 1
                            border.color: sel || tierBtn.activeFocus ? menu.theme.accent : menu.theme.menuBorder
                            activeFocusOnTab: true
                            Accessible.role: Accessible.Button
                            Accessible.name: tierBtn.modelData.label
                            Keys.onReturnPressed: event => {
                                if (menu.sc3 && menu.sc3.setWriteTier) menu.sc3.setWriteTier(tierBtn.modelData.id);
                                event.accepted = true;
                            }
                            Keys.onSpacePressed: event => {
                                if (menu.sc3 && menu.sc3.setWriteTier) menu.sc3.setWriteTier(tierBtn.modelData.id);
                                event.accepted = true;
                            }
                            Text {
                                anchors.centerIn: parent
                                text: parent.modelData.label
                                color: parent.sel ? menu.theme.accent : menu.theme.menuText
                                font.family: menu.theme.fontUi
                                font.pixelSize: menu.ts - 1.5
                                font.bold: parent.sel
                            }
                            MouseArea {
                                id: tArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: {
                                    if (menu.sc3 && menu.sc3.setWriteTier)
                                        menu.sc3.setWriteTier(parent.modelData.id);
                                }
                            }
                        }
                    }
                }
            }

            Rectangle { width: list.width; height: 1; color: menu.theme.menuBorder }

            // Quick RU / EN switcher
            Item {
                width: list.width
                height: 36
                Text {
                    x: 10
                    anchors.verticalCenter: parent.verticalCenter
                    text: menu.t("settings.ui.language", "Язык меню")
                    color: menu.theme.menuDim
                    font.family: menu.theme.fontUi
                    font.pixelSize: menu.ts - 1
                }
                Row {
                    anchors.right: parent.right
                    anchors.rightMargin: 8
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 4
                    Repeater {
                        model: ["ru", "en"]
                        delegate: Rectangle {
                            id: langBtn
                            required property string modelData
                            readonly property bool sel: menu.lang === modelData
                            objectName: "langBtn-" + modelData
                            width: 44
                            height: 24
                            radius: menu.theme.uiRadius === 0 ? 0 : 4
                            color: sel ? Qt.alpha(menu.theme.accent, 0.2)
                                 : lArea.containsMouse || langBtn.activeFocus ? menu.theme.menuHover : menu.theme.graphBg
                            border.width: 1
                            border.color: sel || langBtn.activeFocus ? menu.theme.accent : menu.theme.menuBorder
                            activeFocusOnTab: true
                            Accessible.role: Accessible.Button
                            Accessible.name: langBtn.modelData.toUpperCase()
                            Keys.onReturnPressed: event => {
                                if (menu.sc3 && menu.sc3.setLanguage) menu.sc3.setLanguage(langBtn.modelData);
                                event.accepted = true;
                            }
                            Keys.onSpacePressed: event => {
                                if (menu.sc3 && menu.sc3.setLanguage) menu.sc3.setLanguage(langBtn.modelData);
                                event.accepted = true;
                            }
                            Text {
                                anchors.centerIn: parent
                                text: parent.modelData.toUpperCase()
                                color: parent.sel ? menu.theme.accent : menu.theme.menuText
                                font.family: menu.theme.fontValue
                                font.pixelSize: menu.ts - 1.5
                                font.bold: parent.sel
                            }
                            MouseArea {
                                id: lArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: {
                                    if (menu.sc3 && menu.sc3.setLanguage)
                                        menu.sc3.setLanguage(parent.modelData);
                                }
                            }
                        }
                    }
                }
            }

            Rectangle { width: list.width; height: 1; color: menu.theme.menuBorder }

            // "All settings..." button
            Rectangle {
                id: allSettingsBtn
                objectName: "allSettingsBtn"
                width: list.width
                height: 36
                radius: menu.theme.uiRadius
                color: allArea.containsMouse || allSettingsBtn.activeFocus ? menu.theme.menuHover : "transparent"
                border.width: allSettingsBtn.activeFocus ? 1 : 0
                border.color: menu.theme.accent
                activeFocusOnTab: true
                Accessible.role: Accessible.Button
                Accessible.name: menu.t("settings.all_settings", "Все настройки…")
                Keys.onReturnPressed: event => { menu.openDialog(); event.accepted = true; }
                Keys.onSpacePressed: event => { menu.openDialog(); event.accepted = true; }
                Text {
                    x: 10
                    anchors.verticalCenter: parent.verticalCenter
                    text: menu.t("settings.all_settings", "Все настройки…")
                    color: menu.theme.accent
                    font.family: menu.theme.fontUi
                    font.pixelSize: menu.ts
                    font.bold: true
                }
                MouseArea {
                    id: allArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: menu.openDialog()
                }
            }
        }
    }
}
