import QtQuick

// Modal Settings dialog inside Sc3Window with 5 compact tabs:
//   "safety" | "daemon" | "obs" | "pipewire" | "ui"
// Reads from sc3.config and writes via sc3.updateConfig / sc3.setWriteTier / sc3.setLanguage.
Item {
    id: dlg
    required property Tokens theme
    required property QtObject sc3
    property string activeTab: "safety"
    signal closeRequested()

    property string wsPortDraft: ""
    property string companionDraft: ""
    property string wsPortError: ""
    property bool urlCopied: false
    property bool diagCopied: false

    Timer {
        id: copiedTimer
        interval: 1800
        onTriggered: dlg.urlCopied = false
    }
    Timer {
        id: diagCopiedTimer
        interval: 1800
        onTriggered: dlg.diagCopied = false
    }

    Connections {
        target: dlg.sc3
        function onConfigChanged() {
            if (!wsPortBox.activeFocus)
                dlg.wsPortDraft = String(dlg.cfg("obs", "overlay_ws_port", 4466));
            if (!pwNodeBox.activeFocus)
                dlg.companionDraft = String(dlg.cfg("pipewire", "companion_filter_node", ""));
        }
    }

    function t(k, fallback) {
        void(dlg.sc3.lang);
        const s = dlg.sc3 && dlg.sc3.tr ? dlg.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    function cfg(sec, key, fallback) {
        const c = sc3.config;
        if (c && c[sec] && c[sec][key] !== undefined && c[sec][key] !== null)
            return c[sec][key];
        return fallback;
    }
    function patchCfg(sec, key, val) {
        if (!sc3 || !sc3.updateConfig) return;
        const obj = {};
        obj[sec] = {};
        obj[sec][key] = val;
        sc3.updateConfig(obj);
    }

    Component.onCompleted: {
        wsPortDraft = String(cfg("obs", "overlay_ws_port", 4466));
        companionDraft = String(cfg("pipewire", "companion_filter_node", ""));
    }
    onVisibleChanged: {
        if (visible) {
            wsPortDraft = String(cfg("obs", "overlay_ws_port", 4466));
            companionDraft = String(cfg("pipewire", "companion_filter_node", ""));
        }
    }

    readonly property real ts: theme.uiTextSize
    readonly property string curTier: sc3.writeTier || String(cfg("safety", "write_tier", "off"))
    readonly property int cpuCeil: Number(cfg("safety", "cpu_ceiling_pct", 92))
    readonly property int ramCeil: Number(cfg("safety", "ram_ceiling_pct", 88))
    readonly property string applyMode: String(cfg("safety", "apply_mode", "auto_debounced"))
    readonly property int pollMs: Number(cfg("polling", "interval_ms", 500))
    readonly property string bgMode: String(cfg("polling", "background_mode", "off"))
    readonly property string activeProf: String(cfg("profiles", "active", ""))
    readonly property bool hotplugApply: Boolean(cfg("profiles", "auto_apply_on_hotplug", true))
    readonly property int hotplugSettleMs: Number(cfg("profiles", "hotplug_settle_ms", 1500))
    readonly property string btnOverwrite: String(cfg("profiles", "on_button_overwrite", "notify"))
    readonly property string abSlotB: String(cfg("profiles", "ab_slot_b", "factory"))
    readonly property var abSlotChoices: ["factory", "clean", "podcast", "stream", "radio", "studio"]
    readonly property bool wsEnabled: Boolean(cfg("obs", "overlay_ws_enabled", false))
    readonly property bool warnDouble: Boolean(cfg("pipewire", "warn_double_processing", true))
    readonly property string curLang: sc3.lang || String(cfg("ui", "language", "ru"))
    readonly property bool closeTray: Boolean(cfg("ui", "close_to_tray", true))

    focus: visible
    Keys.onEscapePressed: event => {
        dlg.closeRequested();
        event.accepted = true;
    }

    // Blocking backdrop
    Rectangle {
        anchors.fill: parent
        color: "#aa000000"
        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.AllButtons
            onClicked: dlg.closeRequested()
            onWheel: wheel => wheel.accepted = true
        }
    }

    Shadow {
        anchors.fill: card
        theme: dlg.theme
        radius: card.radius
        offsetY: 16
        blur: 40
        color: "#b0000000"
    }

    Rectangle {
        id: card
        width: Math.min(700, parent.width - 64)
        height: Math.min(500, parent.height - 64)
        x: Math.round((parent.width - width) / 2)
        y: Math.round(Math.max(24, (parent.height - height) / 2))
        radius: dlg.theme.uiRadius + 4
        color: dlg.theme.menuBg
        border.width: 1
        border.color: dlg.theme.menuBorder

        MouseArea { anchors.fill: parent; onClicked: {} }

        component OptBtn: Rectangle {
            property string text: ""
            property bool sel: false
            property bool primary: false
            signal clicked()
            implicitWidth: oTxt.implicitWidth + 18
            implicitHeight: 28
            radius: dlg.theme.uiRadius === 0 ? 0 : 4
            color: sel || primary ? Qt.alpha(dlg.theme.accent, 0.2)
                 : oArea.containsMouse ? dlg.theme.menuHover : dlg.theme.graphBg
            border.width: 1
            border.color: sel || primary ? dlg.theme.accent : dlg.theme.menuBorder
            Text {
                id: oTxt
                anchors.centerIn: parent
                text: parent.text
                color: parent.sel || parent.primary ? dlg.theme.accent : dlg.theme.menuText
                font.family: dlg.theme.fontUi
                font.pixelSize: dlg.ts - 1
                font.bold: parent.sel || parent.primary
            }
            MouseArea {
                id: oArea
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: parent.clicked()
            }
        }

        component ToggleBtn: Rectangle {
            property bool checked: false
            signal toggled()
            width: 38
            height: 22
            radius: dlg.theme.uiRadius === 0 ? 0 : 11
            color: checked ? dlg.theme.accent : dlg.theme.knobTrack
            Rectangle {
                width: 18; height: 18
                radius: dlg.theme.uiRadius === 0 ? 0 : 9
                y: 2
                x: parent.checked ? parent.width - width - 2 : 2
                color: parent.checked ? dlg.theme.accentDark : dlg.theme.menuText
            }
            MouseArea {
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: parent.toggled()
            }
        }

        component SettingRow: Item {
            property string label: ""
            property string desc: ""
            default property alias control: ctrlSlot.data
            width: parent ? parent.width : 500
            height: desc !== "" ? 50 : 40
            Column {
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - ctrlSlot.width - 20
                spacing: 2
                Text {
                    text: parent.parent.label
                    color: dlg.theme.menuText
                    font.family: dlg.theme.fontUi
                    font.pixelSize: dlg.ts
                }
                Text {
                    visible: parent.parent.desc !== ""
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: parent.parent.desc
                    color: dlg.theme.menuDim
                    font.family: dlg.theme.fontUi
                    font.pixelSize: dlg.ts - 2
                }
            }
            Row {
                id: ctrlSlot
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: 6
            }
            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 1
                color: dlg.theme.graphGrid
            }
        }

        // Header
        Item {
            width: parent.width
            height: 48
            Text {
                x: 20
                anchors.verticalCenter: parent.verticalCenter
                text: dlg.t("settings.title", "Настройки")
                color: dlg.theme.menuText
                font.family: dlg.theme.fontUi
                font.pixelSize: dlg.ts + 4
                font.bold: true
            }
            OptBtn {
                objectName: "closeSettingsDialogBtn"
                anchors.right: parent.right
                anchors.rightMargin: 16
                anchors.verticalCenter: parent.verticalCenter
                implicitWidth: 32
                text: "×"
                onClicked: dlg.closeRequested()
            }
            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 1
                color: dlg.theme.menuBorder
            }
        }

        // 5 tabs
        Row {
            x: 20
            y: 58
            spacing: 6
            Repeater {
                model: [
                    { id: "safety", label: dlg.t("settings.tab.safety", "Безопасность") },
                    { id: "daemon", label: dlg.t("settings.tab.daemon", "Служба") },
                    { id: "obs", label: dlg.t("settings.tab.obs", "OBS") },
                    { id: "pipewire", label: dlg.t("settings.tab.pipewire", "PipeWire") },
                    { id: "ui", label: dlg.t("settings.tab.ui", "Интерфейс") }
                ]
                delegate: OptBtn {
                    required property var modelData
                    objectName: "settingsTab-" + modelData.id
                    text: modelData.label
                    sel: dlg.activeTab === modelData.id
                    onClicked: dlg.activeTab = modelData.id
                }
            }
        }

        // Tab content frame
        Rectangle {
            x: 20
            y: 98
            width: parent.width - 40
            height: parent.height - 118
            radius: 6
            color: dlg.theme.drawerCard
            border.width: 1
            border.color: dlg.theme.drawerCardEdge

            // Tab 1: Safety
            Column {
                visible: dlg.activeTab === "safety"
                x: 16; y: 12; width: parent.width - 32
                spacing: 4

                SettingRow {
                    label: dlg.t("settings.safety.write_tier", "Уровень допуска записи")
                    desc: dlg.t("tier." + dlg.curTier + ".desc", "")
                    OptBtn { text: "off"; sel: dlg.curTier === "off"; onClicked: if (dlg.sc3.setWriteTier) dlg.sc3.setWriteTier("off") }
                    OptBtn { text: "dsp_safe"; sel: dlg.curTier === "dsp_safe"; onClicked: if (dlg.sc3.setWriteTier) dlg.sc3.setWriteTier("dsp_safe") }
                    OptBtn { text: "dsp_full"; sel: dlg.curTier === "dsp_full"; onClicked: if (dlg.sc3.setWriteTier) dlg.sc3.setWriteTier("dsp_full") }
                }
                SettingRow {
                    label: dlg.t("settings.safety.cpu_ceiling", "Лимит CPU DSP (%)")
                    OptBtn { implicitWidth: 28; text: "−"; onClicked: dlg.patchCfg("safety", "cpu_ceiling_pct", Math.max(50, dlg.cpuCeil - 1)) }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        width: 46; horizontalAlignment: Text.AlignHCenter
                        text: dlg.cpuCeil + "%"
                        color: dlg.theme.menuText; font.family: dlg.theme.fontValue; font.pixelSize: dlg.ts; font.bold: true
                    }
                    OptBtn { implicitWidth: 28; text: "+"; onClicked: dlg.patchCfg("safety", "cpu_ceiling_pct", Math.min(96, dlg.cpuCeil + 1)) }
                }
                SettingRow {
                    label: dlg.t("settings.safety.ram_ceiling", "Лимит RAM DSP (%)")
                    OptBtn { implicitWidth: 28; text: "−"; onClicked: dlg.patchCfg("safety", "ram_ceiling_pct", Math.max(50, dlg.ramCeil - 1)) }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        width: 46; horizontalAlignment: Text.AlignHCenter
                        text: dlg.ramCeil + "%"
                        color: dlg.theme.menuText; font.family: dlg.theme.fontValue; font.pixelSize: dlg.ts; font.bold: true
                    }
                    OptBtn { implicitWidth: 28; text: "+"; onClicked: dlg.patchCfg("safety", "ram_ceiling_pct", Math.min(95, dlg.ramCeil + 1)) }
                }
                SettingRow {
                    label: dlg.t("settings.safety.apply_mode", "Режим применения")
                    OptBtn {
                        text: dlg.t("settings.safety.apply_mode.auto_debounced", "Авто")
                        sel: dlg.applyMode === "auto_debounced"
                        onClicked: dlg.patchCfg("safety", "apply_mode", "auto_debounced")
                    }
                    OptBtn {
                        text: dlg.t("settings.safety.apply_mode.manual_batch", "Вручную")
                        sel: dlg.applyMode === "manual_batch"
                        onClicked: dlg.patchCfg("safety", "apply_mode", "manual_batch")
                    }
                }
            }

            // Tab 2: Daemon
            Flickable {
                visible: dlg.activeTab === "daemon"
                x: 16; y: 12; width: parent.width - 32; height: parent.height - 24
                contentWidth: width
                contentHeight: daemonCol.implicitHeight
                clip: true

                Column {
                    id: daemonCol
                    width: parent.width
                    spacing: 4

                    SettingRow {
                        label: dlg.t("settings.daemon.status", "Состояние службы")
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.sc3.daemonConnected
                                  ? dlg.t("settings.daemon.connected", "Подключена")
                                  : dlg.t("settings.daemon.disconnected", "Не подключена")
                            color: dlg.sc3.daemonConnected ? dlg.theme.statusOk : dlg.theme.menuDim
                            font.family: dlg.theme.fontUi; font.pixelSize: dlg.ts; font.bold: true
                        }
                    }
                    SettingRow {
                        label: dlg.t("settings.daemon.poll_interval", "Интервал опроса (мс)")
                        OptBtn { implicitWidth: 28; text: "−"; onClicked: dlg.patchCfg("polling", "interval_ms", Math.max(500, dlg.pollMs - 250)) }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            width: 58; horizontalAlignment: Text.AlignHCenter
                            text: dlg.pollMs + " ms"
                            color: dlg.theme.menuText; font.family: dlg.theme.fontValue; font.pixelSize: dlg.ts - 1; font.bold: true
                        }
                        OptBtn { implicitWidth: 28; text: "+"; onClicked: dlg.patchCfg("polling", "interval_ms", Math.min(10000, dlg.pollMs + 250)) }
                    }
                    SettingRow {
                        label: dlg.t("settings.daemon.background_mode", "Фоновый режим")
                        OptBtn {
                            text: dlg.t("settings.daemon.background_mode.off", "Выкл.")
                            sel: dlg.bgMode === "off"
                            onClicked: dlg.patchCfg("polling", "background_mode", "off")
                        }
                        OptBtn {
                            text: dlg.t("settings.daemon.background_mode.drift_only", "Дрейф")
                            sel: dlg.bgMode === "drift_only"
                            onClicked: dlg.patchCfg("polling", "background_mode", "drift_only")
                        }
                    }
                    SettingRow {
                        label: dlg.t("settings.daemon.active_profile", "Активный профиль")
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.activeProf !== "" ? dlg.activeProf : dlg.t("settings.daemon.active_none", "Не задан")
                            color: dlg.activeProf !== "" ? dlg.theme.accent : dlg.theme.menuDim
                            font.family: dlg.theme.fontValue; font.pixelSize: dlg.ts - 1
                        }
                        OptBtn {
                            visible: dlg.activeProf !== ""
                            text: dlg.t("settings.daemon.clear", "Сбросить")
                            onClicked: dlg.patchCfg("profiles", "active", "")
                        }
                    }
                    SettingRow {
                        label: dlg.t("settings.daemon.ab_slot_b", "Профиль для слота B")
                        OptBtn {
                            objectName: "settingsAbSlotBBtn"
                            text: dlg.abSlotB
                            onClicked: {
                                const idx = dlg.abSlotChoices.indexOf(dlg.abSlotB);
                                const next = dlg.abSlotChoices[(idx + 1) % dlg.abSlotChoices.length];
                                dlg.patchCfg("profiles", "ab_slot_b", next);
                            }
                        }
                    }
                    SettingRow {
                        label: dlg.t("settings.daemon.auto_apply_hotplug", "Автоприменение при подключении")
                        ToggleBtn {
                            checked: dlg.hotplugApply
                            onToggled: dlg.patchCfg("profiles", "auto_apply_on_hotplug", !dlg.hotplugApply)
                        }
                    }
                    SettingRow {
                        label: dlg.t("settings.daemon.hotplug_settle", "Пауза после подключения (мс)")
                        OptBtn { implicitWidth: 28; text: "−"; onClicked: dlg.patchCfg("profiles", "hotplug_settle_ms", Math.max(500, dlg.hotplugSettleMs - 250)) }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            width: 64; horizontalAlignment: Text.AlignHCenter
                            text: dlg.hotplugSettleMs + " ms"
                            color: dlg.theme.menuText; font.family: dlg.theme.fontValue; font.pixelSize: dlg.ts - 1; font.bold: true
                        }
                        OptBtn { implicitWidth: 28; text: "+"; onClicked: dlg.patchCfg("profiles", "hotplug_settle_ms", Math.min(10000, dlg.hotplugSettleMs + 250)) }
                    }
                    SettingRow {
                        label: dlg.t("settings.daemon.on_button_overwrite", "При перезаписи кнопкой на корпусе")
                        OptBtn {
                            text: dlg.t("settings.daemon.on_button_overwrite.notify", "Уведомить")
                            sel: dlg.btnOverwrite === "notify"
                            onClicked: dlg.patchCfg("profiles", "on_button_overwrite", "notify")
                        }
                        OptBtn {
                            text: dlg.t("settings.daemon.on_button_overwrite.reapply_on_off", "Вернуть профиль")
                            sel: dlg.btnOverwrite === "reapply_on_off"
                            onClicked: dlg.patchCfg("profiles", "on_button_overwrite", "reapply_on_off")
                        }
                    }
                }
            }

            // Tab 3: OBS
            Column {
                visible: dlg.activeTab === "obs"
                x: 16; y: 12; width: parent.width - 32
                spacing: 4

                SettingRow {
                    label: dlg.t("settings.obs.live_status", "Статус эфира: {status}").replace("{status}", dlg.sc3.live)
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: dlg.sc3.live === "on" && dlg.sc3.onAirTime !== "" ? dlg.sc3.onAirTime : dlg.sc3.live
                        color: dlg.sc3.live === "on" ? dlg.theme.onAir : dlg.theme.menuDim
                        font.family: dlg.theme.fontValue; font.pixelSize: dlg.ts; font.bold: true
                    }
                }
                SettingRow {
                    label: dlg.t("settings.obs.overlay_ws_enabled", "Локальный WebSocket оверлея")
                    ToggleBtn {
                        checked: dlg.wsEnabled
                        onToggled: dlg.patchCfg("obs", "overlay_ws_enabled", !dlg.wsEnabled)
                    }
                }
                SettingRow {
                    label: dlg.t("settings.obs.overlay_ws_port", "Порт WebSocket оверлея")
                    Rectangle {
                        width: 90; height: 28; radius: 4
                        color: dlg.theme.graphBg
                        border.width: 1
                        border.color: wsPortBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                        TextInput {
                            id: wsPortBox
                            anchors.fill: parent
                            anchors.leftMargin: 8; anchors.rightMargin: 8
                            verticalAlignment: TextInput.AlignVCenter
                            color: dlg.theme.menuText
                            font.family: dlg.theme.fontValue
                            font.pixelSize: dlg.ts - 1
                            text: dlg.wsPortDraft
                            onTextEdited: dlg.wsPortDraft = text
                        }
                    }
                    OptBtn {
                        primary: true
                        text: dlg.t("common.save", "Сохранить")
                        onClicked: {
                            const port = Number(dlg.wsPortDraft.trim());
                            if (!Number.isInteger(port) || port < 1024 || port > 65535) {
                                dlg.wsPortError = dlg.t("settings.obs.port_invalid", "Укажите порт от 1024 до 65535");
                                return;
                            }
                            dlg.wsPortError = "";
                            dlg.patchCfg("obs", "overlay_ws_port", port);
                        }
                    }
                }
                Text {
                    visible: dlg.wsPortError !== ""
                    text: dlg.wsPortError
                    color: dlg.theme.onAir
                    font.family: dlg.theme.fontUi
                    font.pixelSize: dlg.ts - 2
                }
                SettingRow {
                    label: dlg.t("settings.obs.overlay_url", "URL оверлея (Browser Source)")
                    Rectangle {
                        width: 220; height: 28; radius: 4
                        color: dlg.theme.graphBg
                        border.width: 1
                        border.color: dlg.theme.menuBorder
                        TextInput {
                            id: overlayUrlBox
                            objectName: "overlayUrlBox"
                            anchors.fill: parent
                            anchors.leftMargin: 8; anchors.rightMargin: 8
                            verticalAlignment: TextInput.AlignVCenter
                            readOnly: true
                            selectByMouse: true
                            clip: true
                            color: dlg.theme.menuText
                            font.family: dlg.theme.fontValue
                            font.pixelSize: dlg.ts - 1
                            text: String(dlg.sc3.overlayUrl || ("http://127.0.0.1:" + dlg.cfg("obs", "overlay_ws_port", 4466) + "/"))
                        }
                    }
                    OptBtn {
                        objectName: "copyOverlayUrlBtn"
                        text: dlg.urlCopied
                            ? dlg.t("settings.obs.copied", "Скопировано")
                            : dlg.t("settings.obs.copy_url", "Копировать URL")
                        onClicked: {
                            if (dlg.sc3 && dlg.sc3.copyText)
                                dlg.sc3.copyText(overlayUrlBox.text);
                            dlg.urlCopied = true;
                            copiedTimer.restart();
                        }
                    }
                }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: dlg.t(
                        "settings.obs.overlay_hint",
                        "Параметры: ?theme=transparent|dark|light&compact=1&lang=ru|en&meter=0|1"
                    )
                    color: dlg.theme.menuDim
                    font.family: dlg.theme.fontUi
                    font.pixelSize: dlg.ts - 2
                }
            }

            // Tab 4: PipeWire
            Column {
                visible: dlg.activeTab === "pipewire"
                x: 16; y: 12; width: parent.width - 32
                spacing: 8

                SettingRow {
                    label: dlg.t("settings.pipewire.companion_node", "Имя узла внешнего фильтра")
                    Rectangle {
                        width: 220; height: 28; radius: 4
                        color: dlg.theme.graphBg
                        border.width: 1
                        border.color: pwNodeBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                        TextInput {
                            id: pwNodeBox
                            anchors.fill: parent
                            anchors.leftMargin: 8; anchors.rightMargin: 8
                            verticalAlignment: TextInput.AlignVCenter
                            color: dlg.theme.menuText
                            font.family: dlg.theme.fontValue
                            font.pixelSize: dlg.ts - 1
                            clip: true
                            text: dlg.companionDraft
                            onTextEdited: dlg.companionDraft = text
                        }
                    }
                    OptBtn {
                        primary: true
                        text: dlg.t("common.save", "Сохранить")
                        onClicked: dlg.patchCfg("pipewire", "companion_filter_node", dlg.companionDraft.trim())
                    }
                }
                SettingRow {
                    label: dlg.t("settings.pipewire.warn_double", "Предупреждать о двойной обработке")
                    ToggleBtn {
                        checked: dlg.warnDouble
                        onToggled: dlg.patchCfg("pipewire", "warn_double_processing", !dlg.warnDouble)
                    }
                }
                Rectangle {
                    visible: !!dlg.sc3.doubleProcessingWarning
                    width: parent.width
                    height: 36
                    radius: 5
                    color: Qt.alpha(dlg.theme.warn, 0.14)
                    border.width: 1
                    border.color: Qt.alpha(dlg.theme.warn, 0.65)
                    Text {
                        x: 12; anchors.verticalCenter: parent.verticalCenter
                        text: dlg.t("routing.double_processing_warning", "Обнаружена двойная обработка.")
                        color: dlg.theme.warn
                        font.family: dlg.theme.fontUi
                        font.pixelSize: dlg.ts - 1.5
                    }
                }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: dlg.t("settings.pipewire.mute_note", "Заглушение микрофона в PipeWire работает и в эфире.")
                    color: dlg.theme.menuDim
                    font.family: dlg.theme.fontUi
                    font.pixelSize: dlg.ts - 1.5
                }
            }

            // Tab 5: UI / Language
            Column {
                visible: dlg.activeTab === "ui"
                x: 16; y: 12; width: parent.width - 32
                spacing: 8

                SettingRow {
                    label: dlg.t("settings.ui.language", "Язык меню")
                    OptBtn {
                        text: "Русский"
                        sel: dlg.curLang === "ru"
                        onClicked: {
                            if (dlg.sc3 && dlg.sc3.setLanguage) dlg.sc3.setLanguage("ru");
                        }
                    }
                    OptBtn {
                        text: "English"
                        sel: dlg.curLang === "en"
                        onClicked: {
                            if (dlg.sc3 && dlg.sc3.setLanguage) dlg.sc3.setLanguage("en");
                        }
                    }
                }
                SettingRow {
                    label: dlg.t("settings.ui.close_to_tray", "Сворачивать в трей")
                    ToggleBtn {
                        checked: dlg.closeTray
                        onToggled: dlg.patchCfg("ui", "close_to_tray", !dlg.closeTray)
                    }
                }
                Rectangle {
                    width: parent.width
                    height: diagCol.implicitHeight + 16
                    radius: 5
                    color: dlg.theme.graphBg
                    border.width: 1
                    border.color: dlg.theme.drawerCardEdge
                    Column {
                        id: diagCol
                        x: 12; y: 8; width: parent.width - 24; spacing: 6
                        readonly property string diagText:
                            "mode=" + (dlg.sc3.daemonConnected ? "ipc" : "direct")
                            + " link=" + (dlg.sc3.connected ? "connected" : "offline")
                            + " live=" + dlg.sc3.live
                            + " tier=" + dlg.curTier
                            + " cpu=" + (dlg.sc3.dspLoadPct >= 0 ? dlg.sc3.dspLoadPct + "%" : "?")
                            + " ram=" + (dlg.sc3.dspRamPct >= 0 ? dlg.sc3.dspRamPct + "%" : "?")
                            + " pw=" + (dlg.sc3.audioPresent ? "ok" : "none")
                        Row {
                            width: parent.width
                            spacing: 8
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                text: dlg.t("settings.ui.diagnostics", "Диагностика")
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 1
                                font.bold: true
                            }
                            Item { width: 1; height: 1 }
                            OptBtn {
                                objectName: "copyDiagnosticsBtn"
                                implicitHeight: 24
                                text: dlg.diagCopied
                                    ? dlg.t("settings.ui.diag_copied", "Сводка скопирована")
                                    : dlg.t("settings.ui.copy_diag", "Копировать сводку")
                                onClicked: {
                                    if (dlg.sc3 && dlg.sc3.copyText) dlg.sc3.copyText(diagCol.diagText);
                                    dlg.diagCopied = true;
                                    diagCopiedTimer.restart();
                                }
                            }
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: diagCol.diagText
                            color: dlg.theme.menuDim
                            font.family: dlg.theme.fontValue
                            font.pixelSize: dlg.ts - 2
                        }
                    }
                }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: dlg.t("settings.ui.panel_note",
                                "Подписи на виртуальном корпусе всегда совпадают с маркировкой SC3 (English).")
                    color: dlg.theme.menuDim
                    font.family: dlg.theme.fontUi
                    font.pixelSize: dlg.ts - 1.5
                }
            }
        }
    }
}
