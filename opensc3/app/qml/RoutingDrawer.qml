import QtQuick

// Routing & Mix drawer: 3-path overview (USB PC path, headphone monitor path, Line In),
// trim controls from dsp.routing.trims, Line In CPU warning + 1-click attenuate, and
// PipeWire/OBS double-processing warning card.
Drawer {
    id: drawer
    required property QtObject sc3

    function t(k, fallback) {
        void(drawer.sc3.lang);
        const s = drawer.sc3 && drawer.sc3.tr ? drawer.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    title: t("routing.title", "Микс и маршрутизация")
    subtitle: t("routing.subtitle", "Шины USB, монитора и музыки")
    collapseText: t("common.collapse", "Свернуть")
    note: t("routing.safe_limit_note", "Мониторные шины и мастер USB ограничены +6 дБ для защиты от клиппинга.")
    bodyHeight: 332

    readonly property var dsp: sc3.dsp || ({})
    readonly property var routing: dsp.routing || null
    readonly property var trims: routing && routing.trims ? routing.trims : ({})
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

    function canWriteTier(tier) {
        if (!sc3.connected || sc3.frozen) return false;
        return tier === "dsp_safe" ? sc3.writeTier !== "off" : sc3.writeTier === "dsp_full";
    }
    function dB(v) {
        if (v === null || v === undefined) return "—";
        const n = Number(v);
        const s = Math.abs(n).toFixed(1).replace(".", ",");
        return (n > 0.05 ? "+" : n < -0.05 ? "−" : "") + s + " " + t("eq.unit.db", "дБ");
    }
    function trimItem(key) {
        return trims && trims[key] ? trims[key] : null;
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
        height: 40

        ParamRow {
            width: parent.width
            theme: drawer.theme
            label: parent.titleText + (parent.nodeHex !== "" ? " (" + parent.nodeHex + ")" : "")
            value: parent.loaded ? (parent.info.value || drawer.dB(parent.info.db)) : "—"
            interactive: parent.editable
            minVal: parent.loaded && parent.info.lo !== undefined ? parent.info.lo : -20
            maxVal: parent.loaded && parent.info.hi !== undefined ? parent.info.hi : (parent.tierReq === "dsp_full" ? 6 : 10)
            step: 0.5
            rawValue: parent.loaded && parent.info.db !== null && parent.info.db !== undefined ? Number(parent.info.db) : 0
            fraction: parent.loaded && parent.info.fraction !== undefined ? Number(parent.info.fraction) : 0.5
            centre: parent.loaded && parent.info.centre !== undefined ? Number(parent.info.centre) : 0.667
            onValueCommitted: v => {
                if (!parent.loaded || !drawer.sc3 || !drawer.sc3.patchParams) return;
                const rounded = Math.round(v * 2) / 2;
                drawer.sc3.patchParams([[parent.info.paramKey, rounded]]);
            }
        }
        Text {
            visible: parent.loaded && !parent.editable && drawer.sc3.writeTier !== "dsp_full" && (parent.info.tier || parent.tierReq) === "dsp_full"
            anchors.right: parent.right
            y: 26
            text: "dsp_full"
            color: drawer.theme.drawerFaint
            font.family: drawer.theme.fontValue
            font.pixelSize: 10
        }
    }

    Row {
        id: cols
        width: drawer.innerWidth
        height: drawer.bodyHeight
        spacing: 14
        readonly property real inner: width - 2 * spacing

        // Path 1: USB (PC)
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
                    spacing: 8
                    TrimRow { trimKey: "mic"; titleText: drawer.t("routing.trim.mic", "MIC в ПК"); nodeHex: "0xAC"; tierReq: "dsp_safe" }
                    TrimRow { trimKey: "fx"; titleText: drawer.t("routing.trim.fx", "Эффекты FX"); nodeHex: "0xAD"; tierReq: "dsp_full" }
                    TrimRow { trimKey: "line"; titleText: drawer.t("routing.trim.line", "LINE IN (в V22: только DAC)"); nodeHex: "0xAE"; tierReq: "dsp_safe" }
                    TrimRow { trimKey: "pad"; titleText: drawer.t("routing.trim.pad", "Пэды"); nodeHex: "0xAF"; tierReq: "dsp_full" }
                    TrimRow { trimKey: "usbMaster"; titleText: drawer.t("routing.trim.usb_master", "Мастер USB"); nodeHex: "0xB0"; tierReq: "dsp_full" }
                }
                Text {
                    y: parent.height - implicitHeight
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: drawer.sc3.lang === "en"
                          ? "USB master (0xB0) is capped at +6 dB to avoid clipping."
                          : "Мастер USB (0xB0) ограничен +6 дБ для защиты от клиппинга."
                    color: drawer.theme.drawerFaint
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                }
            }
        }

        // Path 2: Monitor (Headphones)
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
                    spacing: 8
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
                          ? (drawer.sc3.lang === "en" ? "Monitor trims are capped at +6 dB." : "Мониторные шины ограничены +6 дБ.")
                          : drawer.t("tier.blocked", "Требуется уровень «{tier}»").replace("{tier}", "dsp_full")
                    color: drawer.canWriteFull ? drawer.theme.drawerFaint : drawer.theme.accent
                    font.family: drawer.theme.fontUi
                    font.pixelSize: drawer.ts - 2
                }
            }
        }

        // Path 3: Line In warning + PipeWire/OBS companion filter card
        Column {
            width: cols.inner * 0.32
            height: cols.height
            spacing: 12

            Card {
                theme: drawer.theme
                width: parent.width
                height: 158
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
                                  ? drawer.t("routing.line_in_warning",
                                             "Ползунок Line In поднят (>10 %): проверьте уровень и нагрузку на пути в USB.")
                                  : (drawer.sc3.lang === "en"
                                     ? "Line In fader is low. On V22, 0xAE does not affect USB capture."
                                     : "Ползунок Line In внизу. В стоке V22 узел 0xAE не влияет на USB.")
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
                                text: drawer.sc3.lang === "en"
                                      ? "Attenuate Line In DAC branch (0xAE → −20 dB)"
                                      : "Ослабить DAC-ветку Line In (0xAE → −20 дБ)"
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
                                onClicked: {
                                    if (drawer.sc3 && drawer.sc3.patchParams)
                                        drawer.sc3.patchParams([["line.trim", -20.0]]);
                                }
                            }
                        }
                    }
                }
            }

            Card {
                theme: drawer.theme
                width: parent.width
                height: cols.height - 170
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
                                text: drawer.t("routing.double_processing_warning",
                                               "Обнаружена двойная обработка: внешний фильтр PipeWire активен вместе с DSP SC3.")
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
                                  ? ((drawer.sc3.lang === "en" ? "Companion filter node: " : "Внешний фильтр: ") + drawer.companionNode)
                                  : (drawer.sc3.lang === "en"
                                     ? "No companion PipeWire filter configured (Settings → PipeWire)."
                                     : "Внешний фильтр PipeWire не задан (Настройки → PipeWire).")
                            color: drawer.theme.drawerDim
                            font.family: drawer.theme.fontUi
                            font.pixelSize: drawer.ts - 1.5
                            lineHeight: 1.15
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            text: drawer.t("settings.pipewire.mute_note",
                                           "Заглушение микрофона в PipeWire работает и в эфире.")
                            color: drawer.theme.drawerFaint
                            font.family: drawer.theme.fontUi
                            font.pixelSize: drawer.ts - 2
                        }
                    }
                }
            }
        }
    }
}
