import QtQuick

// Routing & Mix drawer with 3 sub-tabs:
//   "trims" — USB trims (0xAC..0xB0), Monitor trims (0xA7..0xAB), Line In warning, PipeWire check;
//   "music" — Music gate (0x81), Music EQ 1/2 (0xA0 / 0xA1 via EqEditor), Music DRC (0x9D via DrcCard);
//   "rec"   — Record DAC DRC (0x9F via DrcCard) with explicit V22 DAC-only notice.
Drawer {
    id: drawer
    required property QtObject sc3
    property string activeTab: "trims"   // "trims" | "music" | "rec"
    property int musicEqIndex: 1         // 1 = 0xA0, 2 = 0xA1

    function t(k, fallback) {
        void(drawer.sc3.lang);
        const s = drawer.sc3 && drawer.sc3.tr ? drawer.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }
    readonly property bool isEn: drawer.sc3 && drawer.sc3.lang === "en"

    title: t("routing.title", "Микс и маршрутизация")
    subtitle: t("routing.subtitle", "Шины USB, монитора и музыки")
    collapseText: t("common.collapse", "Свернуть")
    note: t("routing.safe_limit_note", "Мониторные шины и мастер USB ограничены +6 дБ для защиты от клиппинга.")
    bodyHeight: 416

    readonly property var dsp: sc3.dsp || ({})
    readonly property var routing: dsp.routing || null
    readonly property var trims: routing && routing.trims ? routing.trims : ({})
    readonly property var musicGateData: routing && routing.musicGate && routing.musicGate.raw ? routing.musicGate : null
    readonly property var musicEq1Data: routing && routing.musicEq1 && routing.musicEq1.slots ? routing.musicEq1 : null
    readonly property var musicEq2Data: routing && routing.musicEq2 && routing.musicEq2.slots ? routing.musicEq2 : null
    readonly property var drcMusicData: routing && routing.drcMusic && routing.drcMusic.threshold !== undefined ? routing.drcMusic : null
    readonly property var drcRecData: dsp.drcRec && dsp.drcRec.threshold !== undefined ? dsp.drcRec : null

    readonly property bool canWriteSafe: sc3.connected && !sc3.frozen && sc3.writeTier !== "off"
    readonly property bool canWriteFull: sc3.connected && !sc3.frozen && sc3.writeTier === "dsp_full"
    readonly property bool lineInHigh: Number(sc3.faderLineIn || 0) > 0.1
    readonly property string companionNode: {
        const cfg = sc3.config;
        return (cfg && cfg.pipewire && cfg.pipewire.companion_filter_node) ? cfg.pipewire.companion_filter_node : "";
    }

    Component.onCompleted: {
        if (sc3 && sc3.requestSectionNodes)
            sc3.requestSectionNodes("routing");
    }
    onActiveTabChanged: {
        if ((activeTab === "music" && (!musicGateData || !musicEq1Data || !musicEq2Data || !drcMusicData))
            || (activeTab === "rec" && !drcRecData)) {
            if (sc3 && sc3.requestSectionNodes)
                sc3.requestSectionNodes("routing");
        }
    }

    function canWriteTier(tier) {
        if (!sc3.connected || sc3.frozen) return false;
        return tier === "dsp_safe" ? sc3.writeTier !== "off" : sc3.writeTier === "dsp_full";
    }
    function fmtNum(v, digits) {
        const s = Number(v || 0).toFixed(digits);
        return isEn ? s : s.replace(".", ",");
    }
    function dB(v) {
        if (v === null || v === undefined) return "—";
        const n = Number(v);
        const sign = n > 0.05 ? "+" : n < -0.05 ? "−" : "";
        return sign + fmtNum(Math.abs(n), 1) + " " + t("eq.unit.db", isEn ? "dB" : "дБ");
    }
    function trimItem(key) {
        return trims && trims[key] ? trims[key] : null;
    }
    function sendPatch(changes) {
        if (!changes || changes.length === 0) return;
        if (drawer.sc3 && drawer.sc3.patchParams)
            drawer.sc3.patchParams(changes);
    }

    component TrimRow: Item {
        property string trimKey: ""
        property string titleText: ""
        property string nodeHex: ""
        property string tierReq: "dsp_full"
        readonly property var info: drawer.trimItem(trimKey)
        readonly property bool loaded: info !== null
        readonly property bool editable: loaded && drawer.canWriteTier(info.tier || tierReq)
        width: parent ? parent.width : 200
        height: 44

        ParamRow {
            width: parent.width
            theme: drawer.theme
            label: parent.titleText + (parent.nodeHex !== "" ? " (" + parent.nodeHex + ")" : "")
            value: parent.loaded ? (parent.info.value || drawer.dB(parent.info.db)) : "—"
            valueFormatter: v => drawer.dB(v)
            interactive: parent.editable
            minVal: parent.loaded && parent.info.lo !== undefined ? parent.info.lo : -20
            maxVal: parent.loaded && parent.info.hi !== undefined ? parent.info.hi : (parent.tierReq === "dsp_full" ? 6 : 10)
            step: 0.5
            dblClickValue: 0
            rawValue: parent.loaded && parent.info.db !== null && parent.info.db !== undefined ? Number(parent.info.db) : 0
            fraction: parent.loaded && parent.info.fraction !== undefined ? Number(parent.info.fraction) : 0.5
            centre: parent.loaded && parent.info.centre !== undefined ? Number(parent.info.centre) : 0.667
            onValueCommitted: v => {
                if (!parent.loaded) return;
                drawer.sendPatch([[parent.info.paramKey, Math.round(v * 2) / 2]]);
            }
        }
        Text {
            visible: parent.loaded && !parent.editable && drawer.sc3.writeTier !== "dsp_full" && (parent.info.tier || parent.tierReq) === "dsp_full"
            anchors.right: parent.right
            y: 28
            text: "dsp_full"
            color: drawer.theme.drawerFaint
            font.family: drawer.theme.fontValue
            font.pixelSize: 10
        }
    }

    // ---- Top sub-tab bar
    Item {
        width: drawer.innerWidth
        height: 28
        Row {
            spacing: 6
            Repeater {
                model: [
                    { id: "trims", label: drawer.t("routing.tab.trims", "Усиления и шины") },
                    { id: "music", label: drawer.t("routing.tab.music", "Музыка DSP") },
                    { id: "rec", label: drawer.t("routing.tab.rec", "Запись DAC") }
                ]
                delegate: Rectangle {
                    required property var modelData
                    readonly property bool sel: drawer.activeTab === modelData.id
                    objectName: "routingTab-" + modelData.id
                    width: rTabTxt.implicitWidth + 24
                    height: 26
                    radius: drawer.theme.uiRadius === 0 ? 0 : 5
                    color: sel ? Qt.alpha(drawer.theme.accent, 0.16)
                         : rTabArea.containsMouse ? drawer.theme.menuHover : drawer.theme.graphBg
                    border.width: 1
                    border.color: sel ? drawer.theme.accent : drawer.theme.drawerCardEdge
                    Text {
                        id: rTabTxt
                        anchors.centerIn: parent
                        text: parent.modelData.label
                        color: parent.sel ? drawer.theme.accent : drawer.theme.drawerText
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 0.5
                        font.bold: parent.sel
                    }
                    MouseArea {
                        id: rTabArea
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: drawer.activeTab = parent.modelData.id
                    }
                }
            }
        }
        Rectangle {
            visible: drawer.activeTab !== "trims" && !drawer.canWriteFull
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            height: 22
            width: lockBadgeTxt.implicitWidth + 16
            radius: 11
            color: Qt.alpha(drawer.theme.accent, 0.14)
            border.width: 1
            border.color: Qt.alpha(drawer.theme.accent, 0.5)
            Text {
                id: lockBadgeTxt
                anchors.centerIn: parent
                text: drawer.t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
                color: drawer.theme.accent
                font.family: drawer.theme.fontUi
                font.pixelSize: drawer.ts - 2
            }
        }
    }

    // =========================================================================
    // TAB 1: "trims" — Trims & Buses
    // =========================================================================
    Row {
        id: cols
        visible: drawer.activeTab === "trims"
        y: 36
        width: drawer.innerWidth
        height: drawer.bodyHeight - 36
        spacing: 14
        readonly property real inner: width - 2 * spacing

        Card {
            theme: drawer.theme
            width: cols.inner * 0.34
            height: cols.height
            title: drawer.t("routing.usb_path", "В ПК (USB)")
            badge: drawer.canWriteFull ? "dsp_full" : drawer.canWriteSafe ? "dsp_safe" : "off"
            badgeOn: drawer.canWriteSafe

            Item {
                Column {
                    width: parent.width
                    spacing: 10
                    TrimRow { trimKey: "mic"; titleText: drawer.t("routing.trim.mic", "MIC в ПК"); nodeHex: "0xAC"; tierReq: "dsp_safe" }
                    TrimRow { trimKey: "fx"; titleText: drawer.t("routing.trim.fx", "Эффекты FX"); nodeHex: "0xAD"; tierReq: "dsp_full" }
                    TrimRow { trimKey: "line"; titleText: drawer.t("routing.trim.line", "LINE IN"); nodeHex: "0xAE"; tierReq: "dsp_safe" }
                    TrimRow { trimKey: "pad"; titleText: drawer.t("routing.trim.pad", "Пэды"); nodeHex: "0xAF"; tierReq: "dsp_full" }
                    TrimRow { trimKey: "usbMaster"; titleText: drawer.t("routing.trim.usb_master", "Мастер USB"); nodeHex: "0xB0"; tierReq: "dsp_full" }
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.t("routing.usb_master_note", "Мастер USB (0xB0) ограничен +6 дБ для защиты от клиппинга.")
                    color: drawer.theme.drawerFaint
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                }
            }
        }

        Card {
            theme: drawer.theme
            width: cols.inner * 0.34
            height: cols.height
            title: drawer.t("routing.monitor_path", "Монитор (наушники)")
            badge: drawer.canWriteFull ? "dsp_full" : "locked"
            badgeOn: drawer.canWriteFull

            Item {
                Column {
                    width: parent.width
                    spacing: 10
                    TrimRow { trimKey: "music"; titleText: drawer.t("routing.trim.music", "Музыка"); nodeHex: "0xA7"; tierReq: "dsp_full" }
                    TrimRow { trimKey: "monMic"; titleText: drawer.t("routing.trim.mon_mic", "Монитор: MIC"); nodeHex: "0xA8"; tierReq: "dsp_full" }
                    TrimRow { trimKey: "monEcho"; titleText: drawer.t("routing.trim.mon_echo", "Монитор: эхо"); nodeHex: "0xA9"; tierReq: "dsp_full" }
                    TrimRow { trimKey: "monReverb"; titleText: drawer.t("routing.trim.mon_reverb", "Монитор: реверб"); nodeHex: "0xAA"; tierReq: "dsp_full" }
                    TrimRow { trimKey: "monMaster"; titleText: drawer.t("routing.trim.mon_master", "Мастер монитора"); nodeHex: "0xAB"; tierReq: "dsp_full" }
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.canWriteFull
                          ? drawer.t("routing.mon_note", "Мониторные шины ограничены +6 дБ.")
                          : drawer.t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
                    color: drawer.canWriteFull ? drawer.theme.drawerFaint : drawer.theme.accent
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                }
            }
        }

        Column {
            width: cols.inner * 0.32
            height: cols.height
            spacing: 12

            Card {
                theme: drawer.theme
                width: parent.width
                height: 176
                title: drawer.t("routing.line_in_path", "Линейный вход (Line In)")
                badge: drawer.lineInHigh ? "CPU!" : "ok"
                badgeOn: drawer.lineInHigh

                Item {
                    Column {
                        width: parent.width
                        spacing: 10
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: drawer.lineInHigh
                                  ? drawer.t("routing.line_in_warning", "")
                                  : drawer.t("routing.line_in_low", "")
                            color: drawer.lineInHigh ? drawer.theme.accent : drawer.theme.drawerDim
                            font.family: drawer.theme.fontUi
                            font.pixelSize: drawer.ts - 1.5
                            lineHeight: 1.15
                        }
                        Rectangle {
                            id: attenBtn
                            objectName: "attenuateLineInBtn"
                            width: parent.width
                            height: 32
                            radius: drawer.theme.uiRadius === 0 ? 0 : 5
                            opacity: drawer.canWriteSafe ? 1 : 0.45
                            color: attenArea.containsMouse && drawer.canWriteSafe
                                   ? Qt.alpha(drawer.theme.accent, 0.24)
                                   : Qt.alpha(drawer.theme.accent, 0.12)
                            border.width: 1
                            border.color: Qt.alpha(drawer.theme.accent, 0.65)
                            Text {
                                anchors.centerIn: parent
                                width: parent.width - 12
                                horizontalAlignment: Text.AlignHCenter
                                elide: Text.ElideRight
                                text: drawer.t("routing.attenuate_btn", "Ослабить DAC-ветку Line In (0xAE → −20 дБ)")
                                color: drawer.theme.accent
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 1.5
                                font.bold: true
                            }
                            MouseArea {
                                id: attenArea
                                anchors.fill: parent
                                enabled: drawer.canWriteSafe
                                hoverEnabled: enabled
                                cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                onClicked: drawer.sendPatch([["line.trim", -20.0]])
                            }
                        }
                    }
                }
            }

            Card {
                theme: drawer.theme
                width: parent.width
                height: cols.height - 188
                title: "PipeWire / OBS"
                badge: drawer.sc3.doubleProcessingWarning ? "!" : "ok"
                badgeOn: !drawer.sc3.doubleProcessingWarning

                Item {
                    Column {
                        width: parent.width
                        spacing: 8
                        Rectangle {
                            visible: !!drawer.sc3.doubleProcessingWarning
                            width: parent.width
                            height: dpText.implicitHeight + 14
                            radius: 5
                            color: Qt.alpha(drawer.theme.warn, 0.14)
                            border.width: 1
                            border.color: Qt.alpha(drawer.theme.warn, 0.7)
                            Text {
                                id: dpText
                                x: 8
                                y: 7
                                width: parent.width - 16
                                wrapMode: Text.WordWrap
                                text: drawer.t("routing.double_processing_warning", "")
                                color: drawer.theme.warn
                                font.family: drawer.theme.fontUi
                                font.pixelSize: drawer.ts - 1.5
                                lineHeight: 1.15
                            }
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: drawer.companionNode !== ""
                                  ? drawer.t("routing.companion_active", "Внешний фильтр: {node}").replace("{node}", drawer.companionNode)
                                  : drawer.t("routing.companion_none", "")
                            color: drawer.theme.drawerDim
                            font.family: drawer.theme.fontUi
                            font.pixelSize: drawer.ts - 1.5
                            lineHeight: 1.15
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: drawer.t("settings.pipewire.mute_note", "")
                            color: drawer.theme.drawerFaint
                            font.family: drawer.theme.fontUi
                            font.pixelSize: drawer.ts - 2
                        }
                    }
                }
            }
        }
    }

    // =========================================================================
    // TAB 2: "music" — Music Gate (0x81), Music EQ 1/2 (0xA0/0xA1), Music DRC (0x9D)
    // =========================================================================
    Row {
        id: musicCols
        visible: drawer.activeTab === "music"
        y: 36
        width: drawer.innerWidth
        height: drawer.bodyHeight - 36
        spacing: 14
        readonly property real inner: width - 2 * spacing
        readonly property real gateW: 196
        readonly property real drcW: 274
        readonly property real eqW: inner - gateW - drcW

        // Music Gate (0x81)
        Card {
            theme: drawer.theme
            width: musicCols.gateW
            height: musicCols.height
            title: drawer.t("routing.music_gate", "Шумодав музыки")
            ready: drawer.musicGateData !== null
            badge: ready && drawer.musicGateData.on === false ? drawer.t("gate.off", "выкл") : drawer.t("gate.on", "вкл")
            badgeOn: drawer.musicGateData ? drawer.musicGateData.on !== false : false
            badgeInteractive: drawer.canWriteFull && ready
            pendingText: drawer.t("common.later", "Загрузка…")
            pendingNote: drawer.t("drc.loading_node", "Чтение узла {node}…").replace("{node}", "0x81")
            onBadgeClicked: {
                if (!drawer.canWriteFull || !drawer.musicGateData) return;
                drawer.sendPatch([["music_gate.on", drawer.musicGateData.on === false ? "on" : "off"]]);
            }

            Item {
                Column {
                    width: parent.width
                    spacing: 10
                    readonly property var r: drawer.musicGateData.raw || ({})
                    ParamRow {
                        objectName: "musicGateThresholdRow"
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.threshold", "Порог")
                        value: drawer.dB(parent.r.thresholdDb !== undefined ? parent.r.thresholdDb : -45)
                        valueFormatter: v => drawer.dB(v)
                        interactive: drawer.canWriteFull
                        minVal: -80; maxVal: -20; step: 1
                        rawValue: parent.r.thresholdDb !== undefined ? parent.r.thresholdDb : -45
                        fraction: (rawValue + 80) / 60
                        onValueCommitted: v => drawer.sendPatch([["music_gate.threshold", Math.round(v)]])
                    }
                    ParamRow {
                        objectName: "musicGateRatioRow"
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.ratio", "Степень")
                        value: "1:" + Math.round(parent.r.ratio !== undefined ? parent.r.ratio : 2)
                        valueFormatter: v => "1:" + Math.round(v)
                        interactive: drawer.canWriteFull
                        minVal: 1; maxVal: 10; step: 1
                        rawValue: parent.r.ratio !== undefined ? parent.r.ratio : 2
                        fraction: (rawValue - 1) / 9
                        onValueCommitted: v => drawer.sendPatch([["music_gate.ratio", Math.round(v)]])
                    }
                    ParamRow {
                        objectName: "musicGateAttackRow"
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.attack", "Атака")
                        value: Math.round(parent.r.attackMs !== undefined ? parent.r.attackMs : 3) + " " + drawer.t("eq.unit.ms", "мс")
                        valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.ms", "мс")
                        interactive: drawer.canWriteFull
                        minVal: 1; maxVal: 100; step: 1
                        rawValue: parent.r.attackMs !== undefined ? parent.r.attackMs : 3
                        fraction: (rawValue - 1) / 99
                        onValueCommitted: v => drawer.sendPatch([["music_gate.attack", Math.round(v)]])
                    }
                    ParamRow {
                        objectName: "musicGateReleaseRow"
                        theme: drawer.theme
                        width: parent.width
                        label: drawer.t("gate.release", "Спад")
                        value: Math.round(parent.r.releaseMs !== undefined ? parent.r.releaseMs : 120) + " " + drawer.t("eq.unit.ms", "мс")
                        valueFormatter: v => Math.round(v) + " " + drawer.t("eq.unit.ms", "мс")
                        interactive: drawer.canWriteFull
                        minVal: 10; maxVal: 2000; step: 10
                        rawValue: parent.r.releaseMs !== undefined ? parent.r.releaseMs : 120
                        fraction: (rawValue - 10) / 1990
                        onValueCommitted: v => drawer.sendPatch([["music_gate.release", Math.round(v)]])
                    }
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.t("gate.release_note", "Смена спада вызывает переинициализацию ~15 мс.")
                    color: drawer.theme.drawerFaint
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2.3
                    lineHeight: 1.12
                }
            }
        }

        // Music EQ 1 (0xA0) / Music EQ 2 (0xA1)
        Item {
            width: musicCols.eqW
            height: musicCols.height

            Row {
                width: parent.width
                height: 26
                spacing: 6
                Repeater {
                    model: [
                        { idx: 1, label: drawer.t("routing.music_eq1", "EQ музыки 1") + " (0xA0)" },
                        { idx: 2, label: drawer.t("routing.music_eq2", "EQ музыки 2") + " (0xA1)" }
                    ]
                    delegate: Rectangle {
                        required property var modelData
                        readonly property bool sel: drawer.musicEqIndex === modelData.idx
                        objectName: "musicEqTab-" + modelData.idx
                        width: (parent.width - 6) / 2
                        height: 24
                        radius: drawer.theme.uiRadius === 0 ? 0 : 4
                        color: sel ? Qt.alpha(drawer.theme.accent, 0.16)
                             : meArea.containsMouse ? drawer.theme.menuHover : drawer.theme.graphBg
                        border.width: 1
                        border.color: sel ? drawer.theme.accent : drawer.theme.drawerCardEdge
                        Text {
                            anchors.centerIn: parent
                            text: parent.modelData.label
                            color: parent.sel ? drawer.theme.accent : drawer.theme.drawerText
                            font.family: drawer.theme.fontUi
                            font.pixelSize: drawer.ts - 1.5
                            font.bold: parent.sel
                        }
                        MouseArea {
                            id: meArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: drawer.musicEqIndex = parent.modelData.idx
                        }
                    }
                }
            }

            EqEditor {
                id: musicEq1Editor
                visible: drawer.musicEqIndex === 1
                y: 30
                width: parent.width
                height: parent.height - 30
                theme: drawer.theme
                sc3: drawer.sc3
                prefix: "music_eq1"
                title: drawer.t("eq.music1_title", "EQ музыки 1") + " (0xA0)"
                eqData: drawer.musicEq1Data
                editable: drawer.canWriteFull
                tierRequired: "dsp_full"
                pendingNoteText: drawer.t("drc.loading_node", "Чтение узла {node}…").replace("{node}", "0xA0")
                noteText: drawer.t("eq.music1_note", "")
            }

            EqEditor {
                id: musicEq2Editor
                visible: drawer.musicEqIndex === 2
                y: 30
                width: parent.width
                height: parent.height - 30
                theme: drawer.theme
                sc3: drawer.sc3
                prefix: "music_eq2"
                title: drawer.t("eq.music2_title", "EQ музыки 2") + " (0xA1)"
                eqData: drawer.musicEq2Data
                editable: drawer.canWriteFull
                tierRequired: "dsp_full"
                pendingNoteText: drawer.t("drc.loading_node", "Чтение узла {node}…").replace("{node}", "0xA1")
                noteText: drawer.t("eq.music2_note", "")
            }
        }

        // Music DRC (0x9D)
        DrcCard {
            id: drcMusicCard
            theme: drawer.theme
            sc3: drawer.sc3
            prefix: "drc_music"
            width: musicCols.drcW
            height: musicCols.height
            title: drawer.t("drc.music_title", "DRC музыки") + " (0x9D)"
            drcData: drawer.drcMusicData
            editable: drawer.canWriteFull
            pendingNoteText: drawer.t("drc.loading_node", "Чтение узла {node}…").replace("{node}", "0x9D")
            noteText: drawer.t("drc.music_note", "")
        }
    }

    // =========================================================================
    // TAB 3: "rec" — Rec DAC DRC (0x9F)
    // =========================================================================
    Row {
        id: recCols
        visible: drawer.activeTab === "rec"
        y: 36
        width: drawer.innerWidth
        height: drawer.bodyHeight - 36
        spacing: 14

        DrcCard {
            id: drcRecCard
            theme: drawer.theme
            sc3: drawer.sc3
            prefix: "drc_rec"
            width: 372
            height: recCols.height
            title: drawer.t("drc.rec_title", "DRC записи") + " (0x9F)"
            drcData: drawer.drcRecData
            editable: drawer.canWriteFull
            pendingNoteText: drawer.t("drc.loading_node", "Чтение узла {node}…").replace("{node}", "0x9F")
            noteText: drawer.t("drc.rec_dac_note", "")
        }

        Card {
            theme: drawer.theme
            width: recCols.width - 372 - 14
            height: recCols.height
            title: drawer.t("routing.rec_dac_info_title", "Тракт записи в V22")
            badge: "V22 DAC"
            badgeOn: false

            Item {
                Column {
                    width: parent.width
                    spacing: 12
                    Rectangle {
                        width: parent.width
                        height: recWarnText.implicitHeight + 16
                        radius: 5
                        color: Qt.alpha(drawer.theme.accent, 0.12)
                        border.width: 1
                        border.color: Qt.alpha(drawer.theme.accent, 0.55)
                        Text {
                            id: recWarnText
                            x: 10
                            y: 8
                            width: parent.width - 20
                            wrapMode: Text.WordWrap
                            text: drawer.t("drc.rec_dac_note", "")
                            color: drawer.theme.accent
                            font.family: drawer.theme.fontUi
                            font.pixelSize: drawer.ts - 1
                            font.bold: true
                            lineHeight: 1.2
                        }
                    }
                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: drawer.t("routing.rec_dac_desc", "")
                        color: drawer.theme.drawerDim
                        font.family: drawer.theme.fontUi
                        font.pixelSize: drawer.ts - 0.5
                        lineHeight: 1.3
                    }
                }
            }
        }
    }
}
