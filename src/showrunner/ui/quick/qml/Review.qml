import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// The Review screen: the place list on the left, in the library's column, and one file's finished subtitle on the
// right: the header with its place actions, the quality strip, the filters, the edits that no longer fit, the lines,
// and the keys; or, by the switch in the header, the syncs of the place that need review (SyncReview). `app.review` builds all of it and carries out every action; this only draws and passes keys on.
Item {
    id: screen

    readonly property var review: app.review
    // Built only while the screen shows.
    readonly property var view: visible ? review.view : ({})
    readonly property var rows: view.rows ?? []
    property bool unfitShown: false
    property string note: ""
    property bool warn: false
    readonly property string saveState: view.save ?? ""
    // A note belongs to the file and the state it was said about.
    readonly property string shownFile: (view.head ?? {}).title ?? ""
    readonly property var head: view.head ?? ({})
    // A file that waits for approval: Approve and mux takes Save's place, and ⋯ holds Send back and Mux without it.
    readonly property bool waits: head.waits ?? false
    readonly property var syncView: visible ? review.sync.view : ({})
    readonly property bool syncing: syncView.mode === "sync"
    readonly property var bar: syncView.bar ?? ({})
    // The header has no room for the switch beside its buttons.
    readonly property bool narrow: width - Theme.library_width < Theme.review_header_width

    onShownFileChanged: note = ""
    onSaveStateChanged: if (saveState === "unsaved") note = ""

    function say(text, warning) {
        note = text
        warn = warning ?? false
    }

    function save(place) {
        // A line still being typed is kept first; the save then takes it.
        lines.keepEdit()
        say(review.save(place))
    }

    Shortcut {
        sequence: app.settings.keys.save
        enabled: screen.visible && screen.saveState === "unsaved"
        onActivated: screen.save(false)
    }

    Shortcut {
        sequence: "F7"
        enabled: screen.visible
        onActivated: {
            lines.keepEdit()
            screen.review.sync.next_stretch(true)
        }
    }

    Shortcut {
        sequence: "Shift+F7"
        enabled: screen.visible
        onActivated: {
            lines.keepEdit()
            screen.review.sync.next_stretch(false)
        }
    }

    objectName: "reviewScreen"

    Connections {
        target: screen.review

        function onLine_asked(line) {
            lines.open(line)
        }
    }

    RowLayout {
        anchors.fill: parent
        spacing: Theme.panel_gap

        // The place list: show, season, episode, each with its count of lines that need a look.
        Panel {
            objectName: "reviewPlaces"
            Layout.preferredWidth: Theme.library_width
            Layout.fillHeight: true

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: Theme.space_md
                spacing: Theme.space_xs

                UiText {
                    text: Strings.t(screen.syncing ? "review.sync.places" : "review.places")
                    color: Theme.faint
                    font.pixelSize: Theme.text_xs
                    font.weight: Font.DemiBold
                }

                ListView {
                    id: places

                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    model: screen.view.places ?? []
                    boundsBehavior: Flickable.StopAtBounds
                    ScrollBar.vertical: Scroller {}

                    delegate: Rectangle {
                        required property var modelData

                        width: places.width
                        height: Theme.row_md
                        radius: Theme.radius_sm
                        color: modelData.selected ? Theme.select : "transparent"

                        MouseArea {
                            anchors.fill: parent
                            onClicked: screen.review.pick_place(parent.modelData.id)
                        }

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: Theme.space_md + parent.modelData.depth * Theme.space_xl
                            anchors.rightMargin: Theme.space_md
                            spacing: Theme.space_sm

                            UiText {
                                Layout.fillWidth: true
                                text: parent.parent.modelData.label
                                elide: Text.ElideRight
                            }

                            UiText {
                                visible: parent.parent.modelData.waits > 0
                                text: Strings.t("review.waits_mark")
                                color: Theme.change
                                font.pixelSize: Theme.text_xs
                            }

                            UiText {
                                text: parent.parent.modelData.count
                                color: parent.parent.modelData.tone === "change" ? Theme.change
                                     : parent.parent.modelData.tone === "add" ? Theme.add : Theme.faint
                                font.pixelSize: Theme.text_xs
                            }
                        }
                    }
                }
            }
        }

        Panel {
            Layout.fillWidth: true
            Layout.fillHeight: true

            SyncReview {
                anchors.fill: parent
                anchors.topMargin: Theme.space_lg
                visible: screen.syncing
                sync: screen.review.sync
            }

            ColumnLayout {
                anchors.fill: parent
                anchors.topMargin: Theme.space_lg
                spacing: Theme.space_md
                visible: !screen.syncing

                // The switch on a line of its own: in a narrow window, and where the place's first file has no lines
                // of its own, so no header.
                Segmented {
                    Layout.alignment: Qt.AlignRight
                    Layout.rightMargin: Theme.space_xl
                    Layout.preferredHeight: Theme.row_md
                    visible: (screen.narrow || screen.view.head === undefined) && model.length > 0
                    name: Strings.t("review.mode")
                    model: screen.syncView.switch ?? []
                    current: screen.syncView.mode ?? ""
                    onPicked: key => screen.review.sync.pick(key)
                }

                // The header: the file, its language and steps, and the place actions.
                RowLayout {
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    spacing: Theme.space_md
                    visible: screen.view.head !== undefined

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0

                        RowLayout {
                            spacing: Theme.space_md

                            UiText {
                                objectName: "reviewTitle"
                                text: (screen.view.head ?? {}).title ?? ""
                                font.pixelSize: Theme.text_xl
                                font.weight: Font.DemiBold
                            }

                            UiText {
                                text: (screen.view.head ?? {}).language ?? ""
                                color: Theme.muted
                            }

                            UiText {
                                objectName: "reviewWaiting"
                                visible: screen.waits
                                text: Strings.t("review.waiting")
                                color: Theme.change
                                font.pixelSize: Theme.text_sm
                            }

                            HelpTip {
                                visible: screen.waits
                                topic: "review_approval"
                            }
                        }

                        // One text, so the mark wraps with the line; styled, so only the mark takes the change colour.
                        UiText {
                            readonly property string line: (screen.view.head ?? {}).line ?? ""

                            Layout.fillWidth: true
                            textFormat: Text.StyledText
                            readonly property string marked: screen.head.marked ?? ""

                            text: line.replace(/&/g, "&amp;").replace(/</g, "&lt;")
                                + (screen.saveState === "unsaved" && !screen.waits
                                   ? " <font color='" + Theme.change + "'>" + Strings.t("review.unsaved") + "</font>" : "")
                                + (marked !== ""
                                   ? " " + Strings.t("status.separator") + " <font color='" + Theme.change + "'>" + marked + "</font>" : "")
                            color: Theme.muted
                            font.pixelSize: Theme.text_sm
                            wrapMode: Text.WordWrap
                        }

                        // Which of the file's finished subtitles, when it has several.
                        Flow {
                            Layout.fillWidth: true
                            visible: (screen.view.subtitles ?? []).length > 1
                            spacing: Theme.space_sm

                            Repeater {
                                model: screen.view.subtitles ?? []

                                delegate: ActionButton {
                                    required property int index
                                    required property var modelData

                                    kind: index === screen.view.which ? "outline" : "ghost"
                                    size: Theme.row_sm
                                    text: modelData
                                    onClicked: screen.review.pick_subtitle(index)
                                }
                            }
                        }
                    }

                    Segmented {
                        objectName: "linesSwitch"
                        Layout.alignment: Qt.AlignTop
                        Layout.preferredHeight: Theme.row_md
                        visible: !screen.narrow && model.length > 0
                        name: Strings.t("review.mode")
                        model: screen.syncView.switch ?? []
                        current: screen.syncView.mode ?? ""
                        onPicked: key => {
                            lines.keepEdit()
                            screen.review.sync.pick(key)
                        }
                    }

                    ActionButton {
                        id: fixButton

                        objectName: "fixTiming"
                        Layout.alignment: Qt.AlignTop
                        text: Strings.t("review.fix_timing")
                        iconName: "down"
                        iconAfter: true
                        onClicked: fixMenu.popup(fixButton, 0, fixButton.height)
                    }

                    ActionButton {
                        id: revertButton

                        objectName: "revertMenuButton"
                        Layout.alignment: Qt.AlignTop
                        text: Strings.t("review.revert")
                        iconName: "down"
                        iconAfter: true
                        onClicked: revertMenu.popup(revertButton, 0, revertButton.height)
                    }

                    ActionButton {
                        id: saveButton

                        objectName: "saveMenuButton"
                        Layout.alignment: Qt.AlignTop
                        text: Strings.t("review.save")
                        iconName: "down"
                        iconAfter: true
                        onClicked: saveMenu.popup(saveButton, 0, saveButton.height)
                    }

                    ActionButton {
                        id: moreButton

                        objectName: "moreButton"
                        Layout.alignment: Qt.AlignTop
                        visible: screen.waits
                        iconName: "more"
                        Accessible.name: Strings.t("review.more")
                        onClicked: moreMenu.popup(moreButton, 0, moreButton.height)
                    }

                    // Approve and mux: the click approves this file, ▾ offers every waiting file of the place too. Greyed
                    // while lines sent back are translated again; the tip hangs on the wrapper, as below.
                    Item {
                        Layout.alignment: Qt.AlignTop
                        visible: screen.waits
                        implicitWidth: approveRow.implicitWidth
                        implicitHeight: approveRow.implicitHeight

                        HoverHandler {
                            id: approveHover
                        }

                        Tip {
                            visible: approveHover.hovered && !approveMenu.visible
                            text: Strings.t((screen.head.ready ?? false) ? "review.approve_tip" : "review.sending_tip")
                        }

                        Row {
                            id: approveRow

                            spacing: Theme.stroke

                            ActionButton {
                                objectName: "approveButton"
                                kind: "primary"
                                enabled: screen.head.ready ?? false
                                text: Strings.t("review.approve")
                                onClicked: {
                                    lines.keepEdit()
                                    screen.review.approve(false)
                                }
                            }

                            ActionButton {
                                id: approveMore

                                objectName: "approveMenuButton"
                                kind: "primary"
                                enabled: screen.head.ready ?? false
                                iconName: "down"
                                Accessible.name: Strings.t("review.approve")
                                // Its right edge under the button's, so it stays in the window.
                                onClicked: approveMenu.popup(approveMore, approveMore.width - approveMenu.width, approveMore.height)
                            }
                        }
                    }

                    // The tip hangs on a wrapper: a disabled button gets no hover.
                    Item {
                        visible: !screen.waits
                        Layout.alignment: Qt.AlignTop
                        implicitWidth: writeButton.implicitWidth
                        implicitHeight: writeButton.implicitHeight

                        HoverHandler {
                            id: writeHover
                        }

                        Tip {
                            visible: writeHover.hovered && text !== ""
                            text: screen.saveState === "video" ? Strings.t("review.write.video_tip")
                                : screen.saveState === "apply" ? Strings.t("review.write.apply_tip") : ""
                        }

                        ActionButton {
                            id: writeButton

                            objectName: "writeButton"
                            width: parent.width
                            kind: enabled ? "primary" : "outline"
                            // Open while this file or another of the place has something to write.
                            enabled: screen.saveState === "unsaved" || (screen.view.unsaved_in_place ?? false)
                            text: Strings.t("review.write")
                            iconName: "down"
                            iconAfter: true
                            onClicked: writeMenu.popup(writeButton, 0, writeButton.height)
                        }
                    }
                }

                ActionMenu {
                    id: writeMenu

                    objectName: "writeMenu"
                    actions: [
                        {"key": "file", "text": Strings.t("review.save.file"), "enabled": screen.saveState === "unsaved"},
                        {"key": "place", "text": Strings.t("review.save.place"), "enabled": true}
                    ]
                    onPicked: key => screen.save(key === "place")
                }

                ActionMenu {
                    id: approveMenu

                    objectName: "approveMenu"
                    actions: [
                        {"key": "file", "text": Strings.t("review.approve.file"), "enabled": screen.head.ready ?? false},
                        {"key": "place", "text": screen.head.approve_place ?? "", "enabled": screen.head.place_ready ?? false}
                    ]
                    onPicked: key => {
                        lines.keepEdit()
                        screen.review.approve(key === "place")
                    }
                }

                ActionMenu {
                    id: moreMenu

                    objectName: "moreMenu"
                    actions: [
                        {"key": "send", "text": screen.head.send_back ?? "", "enabled": (screen.head.ready ?? false) && (screen.head.translated ?? false)},
                        {"key": "without", "text": Strings.t("review.mux_without"), "enabled": screen.head.ready ?? false, "group": true}
                    ]
                    onPicked: key => {
                        lines.keepEdit()
                        if (key === "send")
                            screen.review.send_back()
                        else
                            withoutAsk.open()
                    }
                }

                // Mux without it asks once: the video is remade without this subtitle.
                ConfirmPopup {
                    id: withoutAsk

                    objectName: "withoutAsk"
                    heading: screen.head.without_ask ?? ""
                    text: Strings.t("review.without.text")
                    yes: Strings.t("review.mux_without")
                    onAccepted: screen.review.mux_without()
                }

                ActionMenu {
                    id: fixMenu

                    objectName: "fixTimingMenu"
                    actions: [
                        {"key": "file", "text": Strings.t("review.fix.file"), "enabled": true},
                        {"key": "place", "text": Strings.t("review.fix.place"), "enabled": true}
                    ]
                    onPicked: key => {
                        const said = screen.review.fix_timing(key === "place")
                        screen.say(said.text, said.warn)
                    }
                }

                ActionMenu {
                    id: revertMenu

                    actions: [
                        {"key": "line", "text": Strings.t("review.revert.line"), "enabled": lines.lineIndex() >= 0},
                        {"key": "file", "text": Strings.t("review.revert.file"), "enabled": screen.view.edited ?? false},
                        {"key": "place", "text": Strings.t("review.revert.place"), "enabled": true}
                    ]
                    onPicked: key => {
                        if (key === "line")
                            screen.review.revert_line(lines.lineIndex())
                        else if (key === "file")
                            screen.review.revert_file()
                        else
                            screen.review.revert_place()
                    }
                }

                ActionMenu {
                    id: saveMenu

                    actions: [
                        {"key": "file", "text": Strings.t("review.save.file"), "enabled": true},
                        {"key": "place", "text": Strings.t("review.save.place"), "enabled": true}
                    ]
                    onPicked: key => screen.say(screen.review.save_new_file(key === "place"))
                }

                // What approval did, or the lines being translated again: boxed, as the board draws them.
                Rectangle {
                    objectName: "approvalNote"
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    Layout.maximumWidth: approvalText.implicitWidth + 2 * Theme.space_lg
                    Layout.fillWidth: true
                    readonly property string said: (screen.view.sending ?? "") !== "" ? screen.view.sending : (screen.view.note ?? "")
                    visible: said !== ""
                    implicitHeight: approvalText.implicitHeight + 2 * Theme.space_md
                    radius: Theme.radius_md
                    color: Theme.panel_3
                    border.width: Theme.stroke
                    border.color: Theme.line_strong

                    UiText {
                        id: approvalText

                        objectName: "approvalText"
                        anchors.fill: parent
                        anchors.leftMargin: Theme.space_lg
                        anchors.rightMargin: Theme.space_lg
                        verticalAlignment: Text.AlignVCenter
                        text: parent.said
                        wrapMode: Text.WordWrap
                    }
                }

                // What the last action did; boxed where it could do nothing.
                Rectangle {
                    Layout.leftMargin: Theme.space_xl
                    visible: screen.note !== ""
                    implicitWidth: noteText.implicitWidth + (screen.warn ? 2 * Theme.space_lg : 0)
                    implicitHeight: noteText.implicitHeight + (screen.warn ? 2 * Theme.space_md : 0)
                    radius: Theme.radius_md
                    color: screen.warn ? Theme.panel_3 : "transparent"
                    border.width: screen.warn ? Theme.stroke : 0
                    border.color: Theme.change

                    UiText {
                        id: noteText

                        objectName: "reviewNote"
                        anchors.centerIn: parent
                        text: screen.note
                        color: screen.warn ? Theme.ink : Theme.muted
                        font.pixelSize: Theme.text_sm
                    }
                }

                // The quality strip: the report's counts for the lines as they will be written, one chip each, and
                // under them, on a line of its own, a sync that needs review.
                Flow {
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    spacing: Theme.space_sm
                    visible: (screen.view.strip ?? []).length > 0

                    Repeater {
                        model: screen.view.strip ?? []

                        delegate: ActionButton {
                            required property var modelData

                            size: Theme.row_sm
                            text: modelData.text
                            onClicked: screen.review.filter = "look"
                        }
                    }
                }

                UiText {
                    objectName: "reviewSync"
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    visible: (screen.view.sync ?? "") !== ""
                    text: screen.view.sync ?? ""
                    color: Theme.change
                    font.pixelSize: Theme.text_sm
                    wrapMode: Text.WordWrap
                }

                // Where the sync has a stretch to go to, the bar says so in place of the line above.
                Rectangle {
                    objectName: "syncBar"
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    visible: (screen.bar.text ?? "") !== ""
                    implicitHeight: barRow.implicitHeight + 2 * Theme.space_sm
                    radius: Theme.radius_md
                    color: Theme.change_soft
                    border.width: Theme.stroke
                    border.color: Theme.change

                    RowLayout {
                        id: barRow

                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.leftMargin: Theme.space_lg
                        anchors.rightMargin: Theme.space_lg
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: Theme.space_sm

                        UiText {
                            objectName: "syncBarText"
                            Layout.fillWidth: true
                            text: screen.bar.text ?? ""
                            wrapMode: Text.WordWrap
                        }

                        ActionButton {
                            objectName: "syncPrevious"
                            kind: "ghost"
                            size: Theme.row_sm
                            enabled: screen.bar.previous ?? false
                            text: Strings.t("review.sync.previous")
                            onClicked: screen.review.sync.next_stretch(false)
                        }

                        ActionButton {
                            objectName: "syncNext"
                            kind: "ghost"
                            size: Theme.row_sm
                            enabled: screen.bar.next ?? false
                            text: Strings.t("review.sync.next")
                            onClicked: screen.review.sync.next_stretch(true)
                        }

                        // The tip hangs on a wrapper: a disabled button gets no hover.
                        Item {
                            visible: (screen.bar.action ?? "") !== ""
                            implicitWidth: barShift.implicitWidth
                            implicitHeight: barShift.implicitHeight

                            HoverHandler {
                                id: barHover
                            }

                            Tip {
                                visible: barHover.hovered && text !== ""
                                text: (screen.bar.locked ?? false) ? Strings.t("review.sync.locked_tip") : (screen.bar.tip ?? "")
                            }

                            ActionButton {
                                id: barShift

                                objectName: "syncBarShift"
                                kind: "primary"
                                size: Theme.row_sm
                                enabled: (screen.bar.can ?? false) && !(screen.bar.locked ?? false)
                                text: screen.bar.action ?? ""
                                onClicked: {
                                    lines.keepEdit()
                                    screen.review.sync.shift_shown()
                                }
                            }
                        }
                    }
                }

                // The engine doubted its result and the meaning pairs agree, so it is not marked.
                UiText {
                    objectName: "reviewDoubt"
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    visible: (screen.view.doubt ?? "") !== ""
                    text: screen.view.doubt ?? ""
                    color: Theme.faint
                    font.pixelSize: Theme.text_sm
                    wrapMode: Text.WordWrap
                }

                // What pairing the lines by meaning gave the sync.
                UiText {
                    objectName: "reviewMeaning"
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    visible: (screen.view.meaning ?? "") !== ""
                    text: screen.view.meaning ?? ""
                    color: screen.view.meaningTone === "danger" ? Theme.drop : screen.view.meaningTone === "faint" ? Theme.faint : Theme.ink
                    font.pixelSize: Theme.text_sm
                    wrapMode: Text.WordWrap
                }

                Segmented {
                    objectName: "reviewFilters"
                    Layout.leftMargin: Theme.space_xl
                    visible: (screen.view.filters ?? []).length > 0
                    name: Strings.t("review.filters")
                    model: screen.view.filters ?? []
                    current: screen.review.filter
                    onPicked: key => screen.review.filter = key
                }

                // The edits a rerun could not place again, each to put on a line or to drop.
                Rectangle {
                    objectName: "reviewUnfit"
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    visible: (screen.view.unfit ?? []).length > 0
                    implicitHeight: unfitColumn.implicitHeight + 2 * Theme.space_sm
                    radius: Theme.radius_md
                    color: Theme.change_soft
                    border.width: Theme.stroke
                    border.color: Theme.change

                    ColumnLayout {
                        id: unfitColumn

                        anchors.fill: parent
                        anchors.margins: Theme.space_sm
                        spacing: Theme.space_xs

                        RowLayout {
                            Layout.fillWidth: true

                            UiText {
                                Layout.fillWidth: true
                                text: screen.view.unfit_text ?? ""
                                font.pixelSize: Theme.text_sm
                            }

                            ActionButton {
                                kind: "ghost"
                                size: Theme.row_sm
                                text: screen.unfitShown ? Strings.t("review.unfit_hide") : Strings.t("review.unfit_show")
                                onClicked: screen.unfitShown = !screen.unfitShown
                            }
                        }

                        Repeater {
                            model: screen.unfitShown ? (screen.view.unfit ?? []) : []

                            delegate: RowLayout {
                                required property var modelData

                                Layout.fillWidth: true
                                spacing: Theme.space_md

                                UiText {
                                    Layout.fillWidth: true
                                    text: Strings.f("review.unfit_line", {"after": modelData.after, "before": modelData.before})
                                    font.pixelSize: Theme.text_sm
                                    wrapMode: Text.WordWrap
                                }

                                ActionButton {
                                    size: Theme.row_sm
                                    enabled: lines.lineIndex() >= 0
                                    text: Strings.t("review.unfit_place")
                                    onClicked: screen.review.place_unfit(modelData.number, lines.lineIndex())
                                }

                                ActionButton {
                                    kind: "ghost"
                                    size: Theme.row_sm
                                    text: Strings.t("review.unfit_drop")
                                    onClicked: screen.review.drop_unfit(modelData.number)
                                }
                            }
                        }
                    }
                }

                UiText {
                    objectName: "reviewEmpty"
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    Layout.fillWidth: true
                    visible: (screen.view.empty ?? "") !== ""
                    text: screen.view.empty ?? ""
                    color: Theme.muted
                    wrapMode: Text.WordWrap
                }

                LineList {
                    id: lines

                    objectName: "reviewLines"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    rows: screen.rows
                    actions: screen.review
                }

                // The keys, in a line under the lines and in full in Help.
                RowLayout {
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_xl
                    Layout.rightMargin: Theme.space_xl
                    Layout.bottomMargin: Theme.space_md
                    visible: screen.rows.length > 0
                    spacing: Theme.space_md

                    UiText {
                        objectName: "reviewKeys"
                        Layout.fillWidth: true
                        text: Strings.t("review.keys")
                        color: Theme.faint
                        font.pixelSize: Theme.text_xs
                        wrapMode: Text.WordWrap
                    }

                    HelpTip {
                        objectName: "reviewKeysTip"
                        topic: "review_keys"
                    }
                }
            }
        }
    }
}
