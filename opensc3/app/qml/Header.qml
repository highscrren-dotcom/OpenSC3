import QtQuick

// Narrow window header above the panel: connection, sound profile, microphone
// mute, on-air state and settings gear. Supports live RU/EN switching via sc3.tr/sc3.lang.
Rectangle {
    id: header
    required property Tokens theme
    required property QtObject sc3
    property bool profileOpen: false
    property int profileHover: -1
    property bool settingsOpen: false
    signal profileClicked()
    signal refreshClicked()
    signal settingsClicked()
    signal openProfileManager()
    signal openSaveProfile()
    signal openSettingsDialog()

    function t(k, fallback) {
        void(header.sc3.lang);
        const s = header.sc3 && header.sc3.tr ? header.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    readonly property Item profileChip: chip
    readonly property real ts: theme.uiTextSize
    readonly property bool writing: (sc3.writeTitle || "") !== ""
    readonly property string progressText: {
        if (!writing) return "";
        if (sc3.writeTotal > 0)
            return t("header.write_progress", "{title}: {done} из {total}")
                .replace("{title}", sc3.writeTitle)
                .replace("{done}", sc3.writeDone)
                .replace("{total}", sc3.writeTotal);
        if (sc3.writeDone > 0)
            return t("header.write_progress_unknown", "{title}: {done}")
                .replace("{title}", sc3.writeTitle)
                .replace("{done}", sc3.writeDone);
        return t("header.write_waiting", "{title} — ждёт слота")
            .replace("{title}", sc3.writeTitle);
    }

    function linkWord(link) {
        switch (link) {
        case "connected": return t("link.connected", "подключён");
        case "disconnected": return t("link.disconnected", "отключён");
        case "no_access": return t("link.no_access", "нет доступа");
        case "foreign": return t("link.foreign", "чужая прошивка");
        case "error": return t("link.error", "не отвечает");
        default: return link;
        }
    }

    readonly property string statusText: {
        const s = header.sc3;
        if (s.link === "disconnected") return t("header.status_disconnected", "голоса в эфире нет");
        if (s.link === "no_access") return t("header.status_no_access", "нет прав на USB-узел · проверка: sc3 doctor");
        if (s.link === "foreign") return t("header.status_foreign", "сборка не V22 · SC3 не читаем");
        if (s.link === "error") return s.acpNote !== "" ? s.acpNote : t("header.status_error", "чтения ACP не проходят");
        const when = s.lastPoll !== ""
            ? t("header.status_at", "данные на {time}").replace("{time}", s.lastPoll)
            : t("header.status_no_data", "данных ещё нет");
        if (s.frozen) return t("header.status_paused", "опрос SC3 на паузе · {when}").replace("{when}", when);
        if (s.acpNote !== "") return when + " · " + s.acpNote;
        const fw = s.firmware !== "" ? s.firmware : "?";
        const fwLabel = t("header.firmware", "Прошивка {fw}").replace("{fw}", fw);
        return "USB · " + fwLabel + " · "
             + (s.polling ? t("header.status_live", "в реальном времени") : when)
             + (s.audioPresent ? "" : t("header.status_no_pw", " · нет в PipeWire"));
    }

    implicitHeight: theme.headerHeight
    color: theme.headerBg

    component Ui: Text {
        color: header.theme.headerText
        font.family: header.theme.fontUi
        font.pixelSize: header.ts
        anchors.verticalCenter: parent ? parent.verticalCenter : undefined
    }
    component Dot: Rectangle {
        width: 8
        height: 8
        radius: 4
        anchors.verticalCenter: parent ? parent.verticalCenter : undefined
    }

    Rectangle {
        anchors.bottom: parent.bottom
        width: parent.width
        height: 1
        color: header.theme.headerBorder
    }

    // ---- left: device and connection
    readonly property bool compact: width < 1080
    readonly property real linkMinWidth: linkDot.width + sc3Label.implicitWidth + linkWordText.implicitWidth
                                         + refresh.width + 3 * linkRow.spacing
    readonly property real profileBudget: Math.max(120, rightRow.x - 24 - linkMinWidth - (compact ? 24 : 36))

    Row {
        id: linkRow
        anchors.left: parent.left
        anchors.leftMargin: 24
        height: parent.height
        spacing: 9
        Dot {
            id: linkDot
            color: header.sc3.connected ? header.theme.statusOk : header.theme.warn
        }
        Ui {
            id: sc3Label
            text: "SC3"
            font.pixelSize: header.ts + 1
            font.bold: true
            font.letterSpacing: 0.5
        }
        Ui {
            id: linkWordText
            text: header.linkWord(header.sc3.link)
        }
        Ui {
            id: statusLine
            leftPadding: 10
            width: Math.max(0, Math.min(implicitWidth,
                profileRow.x - linkRow.x - header.linkMinWidth - linkRow.spacing - 16))
            elide: Text.ElideRight
            text: header.statusText
            color: header.sc3.connected ? header.theme.headerDim : header.theme.warn
            font.pixelSize: header.ts - 1
        }
        Item {
            id: refresh
            width: 22
            height: 22
            anchors.verticalCenter: parent.verticalCenter
            opacity: header.sc3.busy ? 0.35 : 1
            activeFocusOnTab: true
            Accessible.role: Accessible.Button
            Accessible.name: header.t("header.refresh", "Обновить состояние SC3")
            Keys.onReturnPressed: event => { header.refreshClicked(); event.accepted = true; }
            Keys.onSpacePressed: event => { header.refreshClicked(); event.accepted = true; }
            Rectangle {
                visible: refresh.activeFocus
                anchors.fill: parent
                anchors.margins: -3
                radius: 4
                color: "transparent"
                border.width: 1
                border.color: header.theme.accent
            }
            Glyph {
                anchors.centerIn: parent
                size: 16
                stroke: 2.1
                color: refreshArea.containsMouse || refresh.activeFocus ? header.theme.headerText : header.theme.headerDim
                strokePath: Icons.refresh
            }
            MouseArea {
                id: refreshArea
                anchors.fill: parent
                anchors.margins: -5
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: header.refreshClicked()
            }
        }
    }

    // ---- middle: sound profile
    Row {
        id: profileRow
        anchors.right: rightRow.left
        anchors.rightMargin: header.compact ? 12 : 20
        height: parent.height
        spacing: header.compact ? 6 : 10
        Ui {
            id: profileCaption
            visible: !header.compact
            text: header.t("header.profile", "Профиль")
            color: header.theme.headerDim
        }
        Rectangle {
            id: chip
            anchors.verticalCenter: parent.verticalCenter
            width: chipRow.implicitWidth + 26
            height: header.height - 16
            radius: header.theme.uiRadius
            color: header.profileOpen ? Qt.lighter(header.theme.headerChip, 1.25) : header.theme.headerChip
            border.width: 1
            border.color: header.profileOpen || chip.activeFocus ? header.theme.accent : header.theme.headerChipBorder
            activeFocusOnTab: true
            Accessible.role: Accessible.Button
            Accessible.name: header.t("profile.menu_title", "Профили звука")
            Keys.onReturnPressed: event => { header.profileClicked(); event.accepted = true; }
            Keys.onSpacePressed: event => { header.profileClicked(); event.accepted = true; }
            ProfileMenu {
                id: profileMenu
                objectName: "profileMenu"
                visible: header.profileOpen
                theme: header.theme
                sc3: header.sc3
                forcedHover: header.profileHover
                x: Math.max(14 - (profileRow.x + chip.x),
                            Math.min(0, header.width - 14 - (profileRow.x + chip.x) - width))
                y: chip.height + 6
                onPicked: header.profileClicked()
                onOpenManager: header.openProfileManager()
                onOpenSaveProfile: header.openSaveProfile()
            }
            Row {
                id: chipRow
                anchors.centerIn: parent
                height: parent.height
                spacing: 7
                Ui {
                    objectName: "profileLabel"
                    text: header.writing ? header.progressText
                        : header.sc3.profile !== "" ? header.sc3.profile
                        : header.sc3.connected ? "…" : header.t("common.none", "нет")
                    width: Math.min(implicitWidth, Math.max(40,
                        header.profileBudget
                        - (header.compact ? 0 : profileCaption.implicitWidth + profileRow.spacing)
                        - (stopButton.visible ? stopButton.width + profileRow.spacing : 0)
                        - 26 - 7 - 14))
                    elide: Text.ElideRight
                    color: header.writing ? header.theme.accent
                         : header.sc3.profile !== "" ? header.theme.headerText : header.theme.headerDim
                    font.bold: header.writing || header.sc3.profile !== ""
                    font.features: { "tnum": 1 }
                }
                Glyph {
                    anchors.verticalCenter: parent.verticalCenter
                    size: 14
                    stroke: 2.4
                    color: header.theme.headerDim
                    strokePath: header.profileOpen ? Icons.chevronUp : Icons.chevronDown
                }
            }
            MouseArea {
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: header.profileClicked()
            }
            Rectangle {
                visible: header.writing && header.sc3.writeTotal > 0
                x: 1
                y: chip.height - 3
                width: (chip.width - 2) * Math.min(1, header.sc3.writeDone / Math.max(1, header.sc3.writeTotal))
                height: 2
                color: header.theme.accent
                Behavior on width {
                    enabled: header.theme.animations
                    NumberAnimation { duration: 300 }
                }
            }
        }
        Rectangle {
            id: stopButton
            objectName: "stopWrite"
            visible: header.writing
            anchors.verticalCenter: parent.verticalCenter
            width: stopText.implicitWidth + 24
            height: header.height - 16
            radius: header.theme.uiRadius
            color: stopArea.containsMouse ? Qt.alpha(header.theme.warn, 0.22) : Qt.alpha(header.theme.warn, 0.12)
            border.width: 1
            border.color: stopButton.activeFocus ? header.theme.accent : Qt.alpha(header.theme.warn, 0.7)
            activeFocusOnTab: true
            Accessible.role: Accessible.Button
            Accessible.name: header.t("common.stop", "Стоп")
            Keys.onReturnPressed: event => { if (header.sc3 && header.sc3.stopWrite) header.sc3.stopWrite(); event.accepted = true; }
            Keys.onSpacePressed: event => { if (header.sc3 && header.sc3.stopWrite) header.sc3.stopWrite(); event.accepted = true; }
            Ui {
                id: stopText
                anchors.centerIn: parent
                text: header.t("common.stop", "Стоп")
                font.bold: true
            }
            MouseArea {
                id: stopArea
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: header.sc3.stopWrite()
            }
        }
    }

    // ---- right: mic mute, on-air, gear
    Row {
        id: rightRow
        anchors.right: parent.right
        anchors.rightMargin: 24
        height: parent.height
        spacing: header.compact ? 10 : 20

        Row {
            visible: (header.sc3.muteMic && header.sc3.connected) || (header.sc3.pipewireMute && header.sc3.audioPresent)
            height: parent.height
            spacing: 7
            Item {
                width: 18
                height: 18
                anchors.verticalCenter: parent.verticalCenter
                Glyph { size: 18; stroke: 1.9; color: header.theme.headerText; strokePath: Icons.micStroke }
                Glyph { size: 18; stroke: 2.2; color: header.theme.warn; strokePath: Icons.slash }
            }
            Ui {
                text: header.compact
                      ? (header.sc3.pipewireMute ? header.t("header.mute_pw_short", "Mute (PW)") : header.t("header.mute_hw_short", "Mute"))
                      : (header.sc3.pipewireMute
                         ? header.t("header.mute_pw", "Микрофон заглушён (PipeWire)")
                         : header.t("header.mute_hw", "Микрофон заглушён"))
            }
        }

        Row {
            visible: header.sc3.live === "off"
            height: parent.height
            spacing: 8
            Dot {
                color: "transparent"
                border.width: 1.5
                border.color: header.theme.headerDim
            }
            Ui {
                text: header.t("header.off_air", "Не в эфире")
                color: header.theme.headerDim
            }
        }
        Rectangle {
            visible: header.sc3.live === "on"
            anchors.verticalCenter: parent.verticalCenter
            width: live.implicitWidth + 24
            height: header.height - 18
            radius: height / 2
            color: Qt.alpha(header.theme.onAir, 0.16)
            border.width: 1
            border.color: Qt.alpha(header.theme.onAir, 0.7)
            Row {
                id: live
                anchors.centerIn: parent
                height: parent.height
                spacing: 8
                Dot { color: header.theme.onAir }
                Ui { text: header.t("header.on_air", "В ЭФИРЕ"); font.bold: true; font.letterSpacing: 0.8 }
                Ui {
                    visible: header.sc3.onAirTime !== ""
                    text: header.sc3.onAirTime
                    color: header.theme.headerDim
                    font.features: { "tnum": 1 }
                }
            }
        }
        Rectangle {
            visible: header.sc3.live === "unknown"
            anchors.verticalCenter: parent.verticalCenter
            width: unknownLive.implicitWidth + 24
            height: header.height - 18
            radius: height / 2
            color: header.theme.headerChip
            border.width: 1
            border.color: header.theme.headerChipBorder
            Row {
                id: unknownLive
                anchors.centerIn: parent
                height: parent.height
                spacing: 8
                Dot {
                    color: "transparent"
                    border.width: 1.5
                    border.color: header.theme.onAir
                }
                Ui { text: header.t("header.live_unknown", "Эфир не определён") }
            }
        }

        Item {
            id: gear
            objectName: "settingsGear"
            width: 22
            height: 22
            anchors.verticalCenter: parent.verticalCenter
            activeFocusOnTab: true
            Accessible.role: Accessible.Button
            Accessible.name: header.t("header.settings", "Настройки")
            Keys.onReturnPressed: event => { header.settingsClicked(); event.accepted = true; }
            Keys.onSpacePressed: event => { header.settingsClicked(); event.accepted = true; }
            Rectangle {
                visible: gear.activeFocus
                anchors.fill: parent
                anchors.margins: -3
                radius: 4
                color: "transparent"
                border.width: 1
                border.color: header.theme.accent
            }
            Glyph {
                anchors.centerIn: parent
                size: 18
                stroke: 1.8
                color: gearArea.containsMouse || header.settingsOpen || gear.activeFocus ? header.theme.headerText : header.theme.headerDim
                strokePath: Icons.gear
            }
            MouseArea {
                id: gearArea
                anchors.fill: parent
                anchors.margins: -5
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: header.settingsClicked()
            }
            SettingsMenu {
                visible: header.settingsOpen
                theme: header.theme
                sc3: header.sc3
                x: gear.width + 10 - width
                y: gear.height + 13
                onOpenDialog: {
                    header.settingsClicked();
                    header.openSettingsDialog();
                }
            }
        }
    }
}
