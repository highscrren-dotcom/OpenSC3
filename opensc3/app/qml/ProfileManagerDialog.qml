import QtQuick

// Modal Profile Manager dialog inside Sc3Window:
//   - profileErrors warning banner
//   - profile list with built-in badge, Apply, Delete (user profiles only)
//   - Save new profile form (slug + title)
//   - Capture factory snapshot + A/B slot B selector
Item {
    id: dlg
    required property Tokens theme
    required property QtObject sc3
    signal closeRequested()

    property string slugInput: ""
    property string titleInput: ""
    property string slugError: ""

    function t(k, fallback) {
        void(dlg.sc3.lang);
        const s = dlg.sc3 && dlg.sc3.tr ? dlg.sc3.tr(k) : k;
        return (!s || s === k) && fallback !== undefined ? fallback : s;
    }

    readonly property real ts: theme.uiTextSize
    readonly property var profiles: sc3.profiles || []
    readonly property var errKeys: Object.keys(sc3.profileErrors || ({}))
    readonly property string slotB: (sc3.config && sc3.config.profiles && sc3.config.profiles.ab_slot_b) || "factory"
    readonly property bool writable: (sc3.writeTier || "off") !== "off"

    function slotBChoices() {
        const out = ["factory"];
        for (const p of profiles) {
            const sl = p.slug || "";
            if (sl !== "" && out.indexOf(sl) < 0) out.push(sl);
        }
        return out;
    }
    function cycleSlotB() {
        const list = slotBChoices();
        const idx = list.indexOf(slotB);
        const next = list[(idx + 1) % list.length];
        if (sc3 && sc3.updateConfig)
            sc3.updateConfig({ profiles: { ab_slot_b: next } });
    }
    function validSlug(s) {
        return /^[a-z0-9][a-z0-9_-]{0,47}$/.test(s);
    }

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
        width: Math.min(720, parent.width - 64)
        height: Math.min(580, parent.height - 64)
        x: Math.round((parent.width - width) / 2)
        y: Math.round(Math.max(24, (parent.height - height) / 2))
        radius: dlg.theme.uiRadius + 4
        color: dlg.theme.menuBg
        border.width: 1
        border.color: dlg.theme.menuBorder

        // Absorb clicks inside the dialog card
        MouseArea { anchors.fill: parent; onClicked: {} }

        component DlgBtn: Rectangle {
            property string text: ""
            property bool primary: false
            property bool danger: false
            property bool enabledBtn: true
            signal clicked()
            implicitWidth: lbl.implicitWidth + 20
            implicitHeight: 30
            radius: dlg.theme.uiRadius === 0 ? 0 : 5
            opacity: enabledBtn ? 1 : 0.4
            color: primary ? Qt.alpha(dlg.theme.accent, dArea.containsMouse && enabledBtn ? 0.28 : 0.16)
                 : danger ? Qt.alpha(dlg.theme.warn, dArea.containsMouse && enabledBtn ? 0.24 : 0.12)
                 : dArea.containsMouse && enabledBtn ? dlg.theme.menuHover : dlg.theme.graphBg
            border.width: 1
            border.color: primary ? dlg.theme.accent
                        : danger ? Qt.alpha(dlg.theme.warn, 0.65) : dlg.theme.menuBorder
            Text {
                id: lbl
                anchors.centerIn: parent
                text: parent.text
                color: parent.primary ? dlg.theme.accent
                     : parent.danger ? dlg.theme.warn : dlg.theme.menuText
                font.family: dlg.theme.fontUi
                font.pixelSize: dlg.ts - 1
                font.bold: parent.primary
            }
            MouseArea {
                id: dArea
                anchors.fill: parent
                enabled: parent.enabledBtn
                hoverEnabled: true
                cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                onClicked: parent.clicked()
            }
        }

        // Title bar
        Item {
            width: parent.width
            height: 48
            Text {
                x: 20
                anchors.verticalCenter: parent.verticalCenter
                text: dlg.t("profile.manager_title", "Менеджер профилей")
                color: dlg.theme.menuText
                font.family: dlg.theme.fontUi
                font.pixelSize: dlg.ts + 4
                font.bold: true
            }
            DlgBtn {
                objectName: "closeProfileManagerBtn"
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

        Column {
            x: 20
            y: 60
            width: parent.width - 40
            height: parent.height - 76
            spacing: 12

            // profileErrors banner
            Rectangle {
                visible: dlg.errKeys.length > 0
                width: parent.width
                height: errCol.implicitHeight + 14
                radius: 5
                color: Qt.alpha(dlg.theme.warn, 0.14)
                border.width: 1
                border.color: Qt.alpha(dlg.theme.warn, 0.65)
                Column {
                    id: errCol
                    x: 12; y: 7
                    width: parent.width - 24
                    spacing: 2
                    Text {
                        text: dlg.t("profile.errors_header", "Ошибки загрузки профилей ({count}):")
                            .replace("{count}", dlg.errKeys.length)
                        color: dlg.theme.warn
                        font.family: dlg.theme.fontUi
                        font.pixelSize: dlg.ts - 1
                        font.bold: true
                    }
                    Repeater {
                        model: dlg.errKeys
                        delegate: Text {
                            required property string modelData
                            width: errCol.width
                            elide: Text.ElideRight
                            text: modelData + ": " + String((dlg.sc3.profileErrors || ({}))[modelData] || "")
                            color: dlg.theme.menuText
                            font.family: dlg.theme.fontValue
                            font.pixelSize: dlg.ts - 2
                        }
                    }
                }
            }

            // Profile list
            Rectangle {
                width: parent.width
                height: parent.height - (dlg.errKeys.length > 0 ? errCol.implicitHeight + 26 : 0) - 146
                radius: 6
                color: dlg.theme.graphBg
                border.width: 1
                border.color: dlg.theme.menuBorder
                clip: true

                Flickable {
                    anchors.fill: parent
                    anchors.margins: 8
                    contentWidth: width
                    contentHeight: pList.implicitHeight
                    clip: true

                    Column {
                        id: pList
                        width: parent.width
                        spacing: 6

                        Text {
                            visible: dlg.profiles.length === 0
                            text: dlg.t("profile.empty", "Профилей пока нет")
                            color: dlg.theme.menuDim
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts
                            padding: 12
                        }

                        Repeater {
                            model: dlg.profiles
                            delegate: Rectangle {
                                id: pRow
                                required property var modelData
                                readonly property string slug: modelData.slug || ""
                                readonly property string title: modelData.title || modelData.name || slug
                                readonly property string desc: modelData.description || modelData.note || ""
                                readonly property bool isBuiltin: !!modelData.builtin
                                readonly property bool active: modelData.active !== undefined ? modelData.active
                                                              : (title === dlg.sc3.profile || (slug !== "" && slug === dlg.sc3.profile))
                                width: pList.width
                                height: 58
                                radius: 5
                                color: active ? Qt.alpha(dlg.theme.accent, 0.1) : dlg.theme.drawerCard
                                border.width: 1
                                border.color: active ? dlg.theme.accent : dlg.theme.drawerCardEdge

                                Column {
                                    x: 12
                                    width: parent.width - 210
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 2
                                    Row {
                                        spacing: 8
                                        Text {
                                            text: pRow.title
                                            color: dlg.theme.menuText
                                            font.family: dlg.theme.fontUi
                                            font.pixelSize: dlg.ts + 0.5
                                            font.bold: true
                                        }
                                        Rectangle {
                                            height: 18
                                            width: bLbl.implicitWidth + 10
                                            radius: 9
                                            color: pRow.isBuiltin ? dlg.theme.headerChip : Qt.alpha(dlg.theme.accent, 0.14)
                                            border.width: 1
                                            border.color: pRow.isBuiltin ? dlg.theme.menuBorder : Qt.alpha(dlg.theme.accent, 0.45)
                                            Text {
                                                id: bLbl
                                                anchors.centerIn: parent
                                                text: pRow.isBuiltin ? dlg.t("profile.builtin", "встроенный")
                                                                     : dlg.t("profile.user", "пользовательский")
                                                color: pRow.isBuiltin ? dlg.theme.menuDim : dlg.theme.accent
                                                font.family: dlg.theme.fontUi
                                                font.pixelSize: 10
                                            }
                                        }
                                        Text {
                                            visible: pRow.slug !== ""
                                            text: pRow.slug
                                            color: dlg.theme.drawerFaint
                                            font.family: dlg.theme.fontValue
                                            font.pixelSize: dlg.ts - 2
                                            anchors.verticalCenter: parent.verticalCenter
                                        }
                                    }
                                    Text {
                                        width: parent.width
                                        elide: Text.ElideRight
                                        text: pRow.desc
                                        color: dlg.theme.menuDim
                                        font.family: dlg.theme.fontUi
                                        font.pixelSize: dlg.ts - 1.5
                                    }
                                }

                                Row {
                                    anchors.right: parent.right
                                    anchors.rightMargin: 10
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 6
                                    DlgBtn {
                                        text: dlg.t("profile.apply", "Применить")
                                        primary: true
                                        enabledBtn: dlg.sc3.connected && !dlg.sc3.frozen && dlg.writable
                                                    && (pRow.slug !== "" || !!pRow.modelData.action)
                                        onClicked: {
                                            if (pRow.slug !== "" && dlg.sc3.applyProfile)
                                                dlg.sc3.applyProfile(pRow.slug);
                                            else if (pRow.modelData.action && dlg.sc3.profileAction)
                                                dlg.sc3.profileAction(pRow.modelData.action);
                                        }
                                    }
                                    DlgBtn {
                                        visible: !pRow.isBuiltin && pRow.slug !== ""
                                        text: dlg.t("common.delete", "Удалить")
                                        danger: true
                                        onClicked: {
                                            if (dlg.sc3 && dlg.sc3.deleteProfile)
                                                dlg.sc3.deleteProfile(pRow.slug);
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // Save new profile form
            Rectangle {
                width: parent.width
                height: 78
                radius: 6
                color: dlg.theme.drawerCard
                border.width: 1
                border.color: dlg.theme.drawerCardEdge

                Column {
                    x: 12; y: 10
                    width: parent.width - 24
                    spacing: 6
                    Row {
                        width: parent.width
                        spacing: 10
                        Text {
                            text: dlg.t("profile.save_as", "Сохранить как…")
                            color: dlg.theme.menuText
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 0.5
                            font.bold: true
                        }
                        Text {
                            visible: dlg.slugError !== ""
                            text: dlg.slugError
                            color: dlg.theme.warn
                            font.family: dlg.theme.fontUi
                            font.pixelSize: dlg.ts - 1.5
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 8
                        Rectangle {
                            width: 180; height: 30; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: slugBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            TextInput {
                                id: slugBox
                                objectName: "newProfileSlug"
                                anchors.fill: parent
                                anchors.leftMargin: 8; anchors.rightMargin: 8
                                verticalAlignment: TextInput.AlignVCenter
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontValue
                                font.pixelSize: dlg.ts - 1
                                clip: true
                                text: dlg.slugInput
                                onTextEdited: {
                                    dlg.slugInput = text.toLowerCase();
                                    dlg.slugError = "";
                                }
                            }
                            Text {
                                visible: slugBox.text === "" && !slugBox.activeFocus
                                x: 8; anchors.verticalCenter: parent.verticalCenter
                                text: "slug (a-z, 0-9, -, _)"
                                color: dlg.theme.drawerFaint
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 2
                            }
                        }
                        Rectangle {
                            width: parent.width - 180 - saveNewBtn.width - 16
                            height: 30; radius: 4
                            color: dlg.theme.graphBg
                            border.width: 1
                            border.color: titleBox.activeFocus ? dlg.theme.accent : dlg.theme.menuBorder
                            TextInput {
                                id: titleBox
                                objectName: "newProfileTitle"
                                anchors.fill: parent
                                anchors.leftMargin: 8; anchors.rightMargin: 8
                                verticalAlignment: TextInput.AlignVCenter
                                color: dlg.theme.menuText
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 1
                                clip: true
                                text: dlg.titleInput
                                onTextEdited: dlg.titleInput = text
                            }
                            Text {
                                visible: titleBox.text === "" && !titleBox.activeFocus
                                x: 8; anchors.verticalCenter: parent.verticalCenter
                                text: dlg.t("profile.title", "Название")
                                color: dlg.theme.drawerFaint
                                font.family: dlg.theme.fontUi
                                font.pixelSize: dlg.ts - 2
                            }
                        }
                        DlgBtn {
                            id: saveNewBtn
                            objectName: "saveProfileBtn"
                            primary: true
                            text: dlg.t("common.save", "Сохранить")
                            enabledBtn: dlg.slugInput.trim() !== ""
                            onClicked: {
                                const sl = dlg.slugInput.trim();
                                const ti = dlg.titleInput.trim() || sl;
                                if (!dlg.validSlug(sl)) {
                                    dlg.slugError = dlg.t("profile.slug", "Имя: a-z, 0-9, -, _");
                                    return;
                                }
                                if (dlg.sc3 && dlg.sc3.saveProfile)
                                    dlg.sc3.saveProfile(sl, ti);
                                dlg.slugInput = "";
                                dlg.titleInput = "";
                                dlg.slugError = "";
                            }
                        }
                    }
                }
            }

            // Bottom row: capture factory + A/B slot B selector
            Item {
                width: parent.width
                height: 34

                Row {
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 10
                    DlgBtn {
                        objectName: "captureFactoryBtn"
                        text: dlg.t("common.capture_factory", "Снять заводской снимок")
                        enabledBtn: dlg.sc3.connected && !dlg.sc3.frozen
                        onClicked: {
                            if (dlg.sc3 && dlg.sc3.captureFactory)
                                dlg.sc3.captureFactory();
                        }
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: dlg.sc3.factoryAvailable
                              ? (dlg.sc3.lang === "en" ? "factory snapshot ready" : "заводской эталон сохранён")
                              : dlg.t("profile.factory_missing", "Заводской снимок ещё не сохранён")
                        color: dlg.sc3.factoryAvailable ? dlg.theme.statusOk : dlg.theme.menuDim
                        font.family: dlg.theme.fontUi
                        font.pixelSize: dlg.ts - 1.5
                    }
                }

                Row {
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 8
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: dlg.t("settings.daemon.ab_slot_b", "Слот B (A/B)") + ":"
                        color: dlg.theme.menuDim
                        font.family: dlg.theme.fontUi
                        font.pixelSize: dlg.ts - 1.5
                    }
                    DlgBtn {
                        text: dlg.slotB
                        onClicked: dlg.cycleSlotB()
                    }
                }
            }
        }
    }
}
