import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// The Subtitles place: the box of the place's subtitle settings, one row each in the order of the work, then one row
// per file with its subtitles now and the finished subtitles its plan makes. A received value is drawn muted with
// where it comes from; the row menu follows the parent again or makes "as it is" the place's own value.
Item {
    id: place

    // Read once: each read of the property converts the whole view for QML.
    readonly property var view: app.subtitles
    readonly property var rows: view.rows ?? []
    readonly property var files: view.files ?? []

    // The height the user gave the settings box with the separator, 0 until then: the box then fits its rows.
    property int chosenHeight: app.subtitles_rows_height()
    // The most the box may take: what the rest of the place needs stays, so the file list never shrinks to nothing.
    readonly property int maxBox: Math.max(
        Theme.tracks_min_height,
        column.height - split.height - 2 * column.spacing - listBox.Layout.minimumHeight)
    readonly property int boxHeight: clampBox(chosenHeight > 0 ? chosenHeight : box.implicitHeight)
    // The widths the user gave the file list's first two columns with their dividers, 0 until then.
    property int chosenFile: app.subtitles_file_width()
    property int chosenNow: app.subtitles_now_width()
    readonly property int fileWidth: clampColumn(chosenFile > 0 ? chosenFile : Theme.subtitles_file_width, nowWidth)
    readonly property int nowWidth: clampColumn(chosenNow > 0 ? chosenNow : Theme.matrix_label, chosenFile > 0
        ? chosenFile : Theme.subtitles_file_width)

    function clampBox(height) {
        return Math.max(Theme.tracks_min_height, Math.min(height, maxBox))
    }

    // A column keeps its least width, and leaves the other one and the plan column theirs.
    function clampColumn(width, other) {
        const room = listColumn.width - 2 * Theme.space_md - 3 * Theme.space_md - Theme.row_md - other - Theme.column_min_width
        return Math.max(Theme.column_min_width, Math.min(width, room))
    }

    ColumnLayout {
        id: column

        anchors.fill: parent
        anchors.margins: Theme.space_lg
        spacing: Theme.space_lg

        Rectangle {
            id: box

            objectName: "subtitlesBox"
            Layout.fillWidth: true
            Layout.preferredHeight: place.boxHeight
            Layout.minimumHeight: Theme.tracks_min_height
            implicitHeight: rows.implicitHeight + 2 * Theme.space_lg
            radius: Theme.radius_lg
            color: Theme.panel
            border.width: Theme.stroke
            border.color: Theme.line

            // Past the height the separator gives the box, its rows scroll, so the file list below keeps its room.
            ScrollPane {
                id: rowScroll

                objectName: "subtitleRows"
                anchors.fill: parent
                anchors.margins: Theme.space_lg
                contentWidth: availableWidth
                clip: true

                ColumnLayout {
                    id: rows

                    width: rowScroll.availableWidth
                    spacing: Theme.space_md

                    UiText {
                        Layout.fillWidth: true
                        text: place.view.title ?? ""
                        font.weight: Font.DemiBold
                    }

                    UiText {
                        Layout.fillWidth: true
                        text: Strings.t("subtitles.box.lead")
                        color: Theme.muted
                        font.pixelSize: Theme.text_sm
                        wrapMode: Text.WordWrap
                    }

                    // Counts, not the rows: a new view then updates the delegates in place, so a segment keeps the
                    // keyboard and an open row menu keeps its row.
                    Repeater {
                        model: place.rows.length

                        delegate: ColumnLayout {
                            id: row

                            required property int index
                            readonly property var modelData: place.rows[index]

                            objectName: "subtitleRow_" + modelData.key
                            // A row no file here can act on steps aside; the line under the rows says why.
                            visible: !(modelData.hidden ?? false)
                            Layout.fillWidth: true
                            spacing: Theme.space_xs

                            // One grid for every row: the label, the control and the mark each keep a column of a fixed
                            // width, all at the top, so a row that wraps onto more lines keeps its label by its first
                            // line.
                            RowLayout {
                                Layout.fillWidth: true
                                Layout.minimumHeight: Theme.row_lg
                                spacing: Theme.space_md

                                UiText {
                                    Layout.preferredWidth: Theme.matrix_label
                                    Layout.preferredHeight: Theme.row_lg
                                    Layout.alignment: Qt.AlignTop
                                    verticalAlignment: Text.AlignVCenter
                                    text: row.modelData.label
                                    color: Theme.muted
                                    font.pixelSize: Theme.text_sm
                                }

                                Segmented {
                                    Layout.alignment: Qt.AlignTop
                                    visible: row.modelData.choices !== undefined
                                    model: row.modelData.choices ?? []
                                    current: row.modelData.value ?? ""
                                    name: row.modelData.label
                                    onPicked: key => app.set_subtitle_choice(row.modelData.key, key)
                                    onGetAsked: program => app.get_program(program)
                                }

                                // Its lines are small controls: the first one is centred on the label's line.
                                Flow {
                                    visible: row.modelData.items !== undefined
                                    Layout.fillWidth: true
                                    Layout.alignment: Qt.AlignTop
                                    Layout.topMargin: (Theme.row_lg - Theme.row_sm) / 2
                                    spacing: Theme.space_sm

                                    Repeater {
                                        model: row.modelData.items ?? []

                                        delegate: Row {
                                            id: item

                                            required property var modelData

                                            spacing: Theme.space_xs

                                            CodeBadge {
                                                anchors.verticalCenter: parent.verticalCenter
                                                code: item.modelData.label
                                                look: item.modelData.off ? "dropped" : "kept"
                                                Accessible.name: item.modelData.name
                                            }

                                            // A set's name opens the rule editor on that set.
                                            UiText {
                                                objectName: "cleanupSetName_" + item.modelData.key
                                                anchors.verticalCenter: parent.verticalCenter
                                                visible: row.modelData.key === "cleanup"
                                                text: item.modelData.name
                                                color: item.modelData.own ? Theme.ink : Theme.muted
                                                font.pixelSize: Theme.text_sm
                                                font.strikeout: item.modelData.off
                                                font.underline: setLink.hovered && !item.modelData.missing
                                                Accessible.role: Accessible.Link

                                                HoverHandler {
                                                    id: setLink

                                                    enabled: !item.modelData.missing
                                                    cursorShape: Qt.PointingHandCursor
                                                }

                                                TapHandler {
                                                    enabled: !item.modelData.missing
                                                    onTapped: app.edit_rule_sets(item.modelData.key)
                                                }
                                            }

                                            UiText {
                                                anchors.verticalCenter: parent.verticalCenter
                                                visible: row.modelData.key === "cleanup" && !item.modelData.missing
                                                text: item.modelData.languages ?? ""
                                                color: Theme.muted
                                                font.pixelSize: Theme.text_sm
                                            }

                                            UiText {
                                                objectName: "cleanupMissing"
                                                anchors.verticalCenter: parent.verticalCenter
                                                visible: item.modelData.missing === true
                                                text: Strings.t("cleanup.missing")
                                                color: Theme.change
                                                font.pixelSize: Theme.text_sm
                                            }

                                            IconButton {
                                                anchors.verticalCenter: parent.verticalCenter
                                                implicitWidth: Theme.row_sm
                                                implicitHeight: Theme.row_sm
                                                iconName: row.modelData.key === "cleanup" ? (item.modelData.off ? "play" : "pause") : (item.modelData.off ? "plus" : "x")
                                                active: item.modelData.off
                                                label: item.modelData.off ? Strings.t("subtitles.item.back") : Strings.t("subtitles.item.off")
                                                enabled: !app.locked
                                                onClicked: app.toggle_subtitle_item(row.modelData.key, item.modelData.key)
                                            }

                                            PlaceMark {
                                                anchors.verticalCenter: parent.verticalCenter
                                                choice: item.modelData.mark
                                                color: choice.over ? Theme.control : Theme.muted
                                                font.pixelSize: Theme.text_sm
                                            }
                                        }
                                    }

                                    ActionButton {
                                        visible: row.modelData.key === "wanted"
                                        kind: "ghost"
                                        size: Theme.row_sm
                                        iconName: "plus"
                                        text: Strings.t("subtitles.wanted.add")
                                        enabled: !app.locked
                                        onClicked: app.pick_wanted_language()
                                    }

                                    ActionButton {
                                        objectName: "namesEdit"
                                        visible: row.modelData.key === "names"
                                        kind: "ghost"
                                        size: Theme.row_sm
                                        iconName: "plus"
                                        text: Strings.t("subtitles.names.edit")
                                        onClicked: namesDialog.open()
                                    }

                                    KeptNamesDialog {
                                        id: namesDialog

                                        row: row.modelData
                                    }

                                    UiText {
                                        objectName: "namesKept"
                                        visible: (row.modelData.kept ?? "") !== ""
                                        height: Theme.row_sm
                                        verticalAlignment: Text.AlignVCenter
                                        text: row.modelData.kept ?? ""
                                        color: Theme.muted
                                        font.pixelSize: Theme.text_sm
                                    }

                                    ActionButton {
                                        id: addSet

                                        objectName: "cleanupAdd"
                                        visible: row.modelData.key === "cleanup"
                                        kind: "ghost"
                                        size: Theme.row_sm
                                        iconName: "plus"
                                        text: Strings.t("cleanup.add")
                                        enabled: !app.locked && (row.modelData.add ?? []).length > 0
                                        onClicked: addMenu.popup(addSet, 0, addSet.height)
                                    }

                                    ActionMenu {
                                        id: addMenu

                                        actions: row.modelData.add ?? []
                                        onPicked: key => Qt.callLater(() => app.add_rule_set(key))
                                    }

                                    ActionButton {
                                        objectName: "cleanupEdit"
                                        visible: row.modelData.key === "cleanup"
                                        kind: "ghost"
                                        size: Theme.row_sm
                                        iconName: "edit"
                                        text: Strings.t("cleanup.edit")
                                        // On the place's first set; a set's own name opens on that set.
                                        onClicked: app.edit_rule_sets((row.modelData.items ?? []).length > 0 ? row.modelData.items[0].key : "")
                                    }

                                    UiText {
                                        objectName: "cleanupCount"
                                        visible: row.modelData.key === "cleanup" && (row.modelData.count ?? "") !== ""
                                        height: Theme.row_sm
                                        verticalAlignment: Text.AlignVCenter
                                        text: row.modelData.count ?? ""
                                        color: Theme.muted
                                        font.pixelSize: Theme.text_sm
                                    }
                                }

                                ColumnLayout {
                                    visible: row.modelData.text !== undefined
                                    Layout.fillWidth: true
                                    Layout.alignment: Qt.AlignTop
                                    spacing: 0

                                    RowLayout {
                                        Layout.fillWidth: true
                                        Layout.minimumHeight: Theme.row_lg
                                        spacing: Theme.space_sm

                                        // Choose sits right after the value; a long value elides before it.
                                        UiText {
                                            objectName: "subtitleValue_" + row.modelData.key
                                            Layout.fillWidth: true
                                            Layout.maximumWidth: implicitWidth
                                            text: row.modelData.text ?? ""
                                            color: row.modelData.received ? Theme.muted : Theme.ink
                                            font.pixelSize: Theme.text_sm
                                            elide: Text.ElideRight
                                        }

                                        ActionButton {
                                            id: pickValue

                                            objectName: row.modelData.key + "Pick"
                                            visible: row.modelData.pick !== undefined
                                            kind: "ghost"
                                            size: Theme.row_sm
                                            iconName: "down"
                                            text: Strings.t("subtitles.reference.pick")
                                            enabled: !app.locked
                                            onClicked: valueMenu.popup(pickValue, 0, pickValue.height)
                                        }

                                        ActionMenu {
                                            id: valueMenu

                                            actions: row.modelData.pick ?? []
                                            onPicked: key => Qt.callLater(() => row.modelData.key === "model" ? app.pick_model(key) : app.pick_reference(key))
                                        }

                                        Item {
                                            Layout.fillWidth: true
                                        }
                                    }

                                    // What each file works against.
                                    UiText {
                                        objectName: "referenceFound"
                                        Layout.fillWidth: true
                                        visible: (row.modelData.found ?? "") !== ""
                                        text: row.modelData.found ?? ""
                                        color: Theme.muted
                                        font.pixelSize: Theme.text_sm
                                        wrapMode: Text.WordWrap
                                        elide: Text.ElideNone
                                    }
                                }

                                Item {
                                    visible: row.modelData.choices !== undefined
                                    Layout.fillWidth: true
                                }

                                // Always in the layout, empty or not: a hidden mark would give its column to the
                                // control and the rows would no longer line up.
                                PlaceMark {
                                    Layout.preferredWidth: Theme.track_mark_width
                                    Layout.preferredHeight: Theme.row_lg
                                    Layout.alignment: Qt.AlignTop
                                    visible: true
                                    horizontalAlignment: Text.AlignRight
                                    verticalAlignment: Text.AlignVCenter
                                    // A list row with nothing in it says "as it is" here, in the column of where values come from.
                                    readonly property var mark: app.field_marks["subtitles." + row.modelData.key] || ({})
                                    readonly property bool empty: (row.modelData.items ?? []).length === 0 && (row.modelData.empty ?? "") !== "" && row.modelData.key !== "wanted"
                                    choice: empty && !mark.from && !mark.over ? ({"from": row.modelData.empty}) : mark
                                    color: choice.over ? Theme.control : Theme.muted
                                    font.pixelSize: Theme.text_sm
                                }

                                HelpTip {
                                    Layout.alignment: Qt.AlignTop
                                    Layout.topMargin: (Theme.row_lg - Theme.help_chip) / 2
                                    topic: row.modelData.help
                                }

                                IconButton {
                                    id: more

                                    objectName: "subtitleMenu_" + row.modelData.key
                                    Layout.alignment: Qt.AlignTop
                                    Layout.topMargin: (Theme.row_lg - Theme.row_sm) / 2
                                    visible: (place.view.follow ?? "") !== ""
                                    implicitWidth: Theme.row_sm
                                    implicitHeight: Theme.row_sm
                                    iconName: "down"
                                    label: row.modelData.label
                                    enabled: !app.locked
                                    onClicked: menu.popup(more, 0, more.height)
                                }

                                ActionMenu {
                                    id: menu

                                    actions: [
                                        {"key": "follow", "text": place.view.follow ?? "", "enabled": row.modelData.own,
                                         "tip": Strings.t(row.modelData.own ? "subtitles.menu.follow_tip" : "subtitles.menu.follow_none_tip")},
                                        {"key": "as_it_is", "text": Strings.t("subtitles.menu.as_it_is"), "enabled": true,
                                         "tip": Strings.t("subtitles.menu.as_it_is_tip")}
                                    ]
                                    onPicked: key => Qt.callLater(() => key === "follow" ? app.follow_subtitles(row.modelData.key) : app.subtitles_as_it_is(row.modelData.key))
                                }
                            }

                            // The files the chosen reference is missing in, and the row's work left out where no engine
                            // can do it: each on a line of its own under the control.
                            UiText {
                                objectName: "referenceFallbacks"
                                Layout.fillWidth: true
                                Layout.leftMargin: Theme.matrix_label + Theme.space_md
                                visible: (row.modelData.fallbacks ?? "") !== ""
                                text: row.modelData.fallbacks ?? ""
                                color: Theme.change
                                font.pixelSize: Theme.text_sm
                                wrapMode: Text.WordWrap
                                elide: Text.ElideNone
                            }

                            UiText {
                                readonly property bool start: row.modelData.server === true
                                                              && app.settings.server.offer !== ""

                                objectName: "subtitleNote_" + row.modelData.key
                                Layout.fillWidth: true
                                Layout.leftMargin: Theme.matrix_label + Theme.space_md
                                visible: text !== ""
                                // A note that the llama.cpp server is not running carries its Start as a link, or says
                                // its model is downloading; other notes stay plain text.
                                textFormat: start ? Text.StyledText : Text.PlainText
                                text: start
                                      ? Strings.f("subtitles.needs.ai_start", {
                                                      note: row.modelData.note,
                                                      start: app.settings.server.offer
                                                  })
                                      : row.modelData.server === true && app.settings.server.downloading !== ""
                                        ? Strings.f("subtitles.needs.ai_downloading", {
                                                        note: row.modelData.note,
                                                        downloading: app.settings.server.downloading
                                                    })
                                        : row.modelData.note ?? ""
                                color: Theme.change
                                linkColor: Theme.control
                                font.pixelSize: Theme.text_sm
                                onLinkActivated: link => app.settings.server.start()
                                wrapMode: Text.WordWrap
                                elide: Text.ElideNone
                            }

                            // The row's settings (Reference: how its starts move; Sync: the engine's; Lines: the chosen
                            // way's), each marked by where its value comes from; an empty field shows what the place
                            // receives, or the default.
                            Flow {
                                objectName: "syncSettings"
                                Layout.fillWidth: true
                                Layout.leftMargin: Theme.matrix_label + Theme.space_md
                                visible: (row.modelData.settings ?? []).length > 0
                                spacing: Theme.space_md

                                // A count, as the rows are: a new view updates the fields in place, so one keeps the
                                // keyboard while the field before it is committed.
                                Repeater {
                                    model: (row.modelData.settings ?? []).length

                                    // A setting may say under its choice why one of them cannot be had yet.
                                    delegate: Column {
                                        id: setting

                                        required property int index
                                        readonly property var modelData: row.modelData.settings[index]

                                        Row {
                                            // One height for fields and choices alike, so a line's labels share a centre.
                                            height: Math.max(implicitHeight, Theme.row_lg)
                                            spacing: Theme.space_sm

                                            UiText {
                                                id: settingLabel

                                                anchors.verticalCenter: parent.verticalCenter
                                                text: setting.modelData.label
                                                color: Theme.muted
                                                font.pixelSize: Theme.text_sm

                                                HoverHandler {
                                                    id: labelHover
                                                }

                                                Tip {
                                                    visible: labelHover.hovered && text !== ""
                                                    text: setting.modelData.tip ?? ""
                                                }
                                            }

                                            InputField {
                                                objectName: "syncSetting_" + setting.modelData.key
                                                anchors.verticalCenter: parent.verticalCenter
                                                visible: setting.modelData.choices === undefined
                                                implicitWidth: Theme.matrix_label
                                                mono: true
                                                label: setting.modelData.label
                                                hoverEnabled: true
                                                Accessible.description: setting.modelData.tip ?? ""
                                                placeholderText: setting.modelData.placeholder
                                                text: setting.modelData.value
                                                enabled: !app.locked
                                                // The view decides what is taken (a number, "." or ","); the field shows
                                                // its answer again, so a refused entry does not stay on screen.
                                                onEditingFinished: {
                                                    app.set_setting(setting.modelData.key, text)
                                                    text = Qt.binding(() => setting.modelData.value)
                                                }

                                                Tip {
                                                    visible: parent.hovered && !parent.activeFocus && text !== ""
                                                    text: setting.modelData.tip ?? ""
                                                }
                                            }

                                            Segmented {
                                                anchors.verticalCenter: parent.verticalCenter
                                                visible: setting.modelData.choices !== undefined
                                                model: setting.modelData.choices ?? []
                                                current: setting.modelData.current ?? ""
                                                name: setting.modelData.label
                                                onPicked: key => app.set_setting(setting.modelData.key, key)
                                                onGetAsked: program => app.get_program(program)
                                            }

                                            PlaceMark {
                                                anchors.verticalCenter: parent.verticalCenter
                                                choice: setting.modelData.mark
                                                color: choice.over ? Theme.control : Theme.muted
                                                font.pixelSize: Theme.text_sm
                                            }
                                        }

                                        UiText {
                                            objectName: "settingNote_" + setting.modelData.key
                                            visible: text !== ""
                                            leftPadding: settingLabel.width + Theme.space_sm
                                            textFormat: Text.StyledText
                                            text: setting.modelData.note ?? ""
                                            color: Theme.muted
                                            linkColor: Theme.control
                                            font.pixelSize: Theme.text_sm
                                            onLinkActivated: link => app.get_program(link)
                                        }
                                    }
                                }
                            }
                        }
                    }

                    UiText {
                        objectName: "subtitleRowsHidden"
                        Layout.fillWidth: true
                        visible: text !== ""
                        text: place.view.hidden ?? ""
                        color: Theme.muted
                        font.pixelSize: Theme.text_sm
                        wrapMode: Text.WordWrap
                    }
                }
            }
        }

        HeightSplit {
            id: split

            objectName: "subtitlesSeparator"
            Layout.fillWidth: true
            name: Strings.t("subtitles.separator")
            value: place.boxHeight
            onAdjusted: height => place.chosenHeight = place.clampBox(height)
            onCommitted: app.save_subtitles_rows_height(place.chosenHeight)
        }

        // The file list, framed as the settings box above it; its first two columns are sized by dividers.
        Rectangle {
            id: listBox

            objectName: "subtitleList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: headings.height + listColumn.spacing + Theme.rows_min_height + 2 * Theme.space_lg
            radius: Theme.radius_lg
            color: Theme.panel
            border.width: Theme.stroke
            border.color: Theme.line

            ColumnLayout {
                id: listColumn

                anchors.fill: parent
                anchors.margins: Theme.space_lg
                spacing: Theme.space_sm
                RowLayout {
                    id: headings

                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_md
                    Layout.rightMargin: Theme.space_md
                    spacing: Theme.space_md

                    UiText {
                        Layout.preferredWidth: Theme.row_md
                        text: Strings.t("subtitles.list.number")
                        color: Theme.faint
                        font.pixelSize: Theme.text_xs
                    }

                    UiText {
                        Layout.preferredWidth: place.fileWidth
                        text: Strings.t("subtitles.list.file")
                        color: Theme.faint
                        font.pixelSize: Theme.text_xs
                    }

                    UiText {
                        objectName: "subtitlesNowHeading"
                        Layout.preferredWidth: place.nowWidth
                        text: Strings.t("subtitles.list.now")
                        color: Theme.faint
                        font.pixelSize: Theme.text_xs
                        Accessible.description: Strings.t("subtitles.list.now_tip")

                        HoverHandler {
                            id: nowHover
                        }

                        Tip {
                            visible: nowHover.hovered
                            text: Strings.t("subtitles.list.now_tip")
                        }
                    }

                    UiText {
                        Layout.fillWidth: true
                        text: Strings.t("subtitles.list.plan")
                        color: Theme.faint
                        font.pixelSize: Theme.text_xs
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: Theme.stroke
                    color: Theme.line
                }

                ScrollPane {
                    id: scroll

                    objectName: "subtitleFiles"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    contentWidth: availableWidth
                    clip: true

                    Column {
                        width: scroll.availableWidth

                        Repeater {
                            model: place.files.length

                            delegate: Item {
                                id: file

                                required property int index
                                readonly property var modelData: place.files[index]

                                width: parent.width
                                height: Math.max(Theme.list_row, plans.implicitHeight + Theme.space_md)

                                // The selected file is the one the Lines panel and the Inspector show.
                                Rectangle {
                                    anchors.fill: parent
                                    z: -1
                                    radius: Theme.radius_md
                                    color: file.modelData.path === app.focus_path ? Theme.select : "transparent"

                                    MouseArea {
                                        objectName: "subtitleFile_" + file.index
                                        anchors.fill: parent
                                        onClicked: app.focus_file(file.modelData.path)
                                    }
                                }

                                FileMenu {
                                    path: file.modelData.path
                                    review: true
                                }

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: Theme.space_md
                                    anchors.rightMargin: Theme.space_md
                                    spacing: Theme.space_md

                                    UiText {
                                        Layout.preferredWidth: Theme.row_md
                                        mono: true
                                        text: file.modelData.number
                                        color: Theme.faint
                                        font.pixelSize: Theme.text_sm
                                    }

                                    UiText {
                                        Layout.preferredWidth: place.fileWidth
                                        text: file.modelData.file
                                        elide: Text.ElideMiddle
                                        font.pixelSize: Theme.text_sm
                                    }

                                    UiText {
                                        Layout.preferredWidth: place.nowWidth
                                        text: file.modelData.now.join("  ")
                                        color: Theme.muted
                                        mono: true
                                        font.pixelSize: Theme.text_xs
                                        elide: Text.ElideRight
                                    }

                                    Column {
                                        id: plans

                                        Layout.fillWidth: true

                                        UiText {
                                            visible: file.modelData.plan.length === 0
                                            text: Strings.t("tracks.rule.as_it_is")
                                            color: Theme.faint
                                            font.pixelSize: Theme.text_sm
                                        }

                                        Repeater {
                                            model: file.modelData.plan

                                            delegate: RowLayout {
                                                required property var modelData

                                                width: plans.width
                                                spacing: Theme.space_sm

                                                CodeBadge {
                                                    Layout.alignment: Qt.AlignTop
                                                    code: modelData.code
                                                    look: modelData.cannot !== "" ? "dropped" : "kept"
                                                }

                                                // Each takes no more than its text needs, so the sync note stays beside
                                                // the steps; where the line is too long, both wrap, a file name with no
                                                // spaces inside itself, so it never runs under the note.
                                                UiText {
                                                    Layout.fillWidth: true
                                                    Layout.maximumWidth: implicitWidth
                                                    wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                                                    elide: Text.ElideNone
                                                    text: modelData.cannot === "" ? modelData.steps : modelData.steps === "" ? modelData.cannot : modelData.steps + " " + Strings.t("status.separator") + " " + modelData.cannot
                                                    color: modelData.cannot !== "" ? Theme.change : modelData.muted ? Theme.muted : Theme.ink
                                                    font.pixelSize: Theme.text_sm
                                                }

                                                // The sync's note, and what pairing by meaning gave it on the line under.
                                                ColumnLayout {
                                                    Layout.fillWidth: true
                                                    Layout.maximumWidth: Math.max(syncFoundText.implicitWidth, syncMeaningText.implicitWidth)
                                                    Layout.alignment: Qt.AlignTop
                                                    spacing: 0

                                                    // What the last sync of this subtitle found, kept by the run.
                                                    UiText {
                                                        id: syncFoundText

                                                        objectName: "syncFound"
                                                        Layout.fillWidth: true
                                                        Layout.maximumWidth: implicitWidth
                                                        wrapMode: Text.WordWrap
                                                        elide: Text.ElideNone
                                                        visible: (modelData.found ?? "") !== ""
                                                        // With a "Get it" link where a program would check it.
                                                        textFormat: (modelData.rich ?? "") !== "" ? Text.StyledText : Text.PlainText
                                                        text: (modelData.rich ?? "") !== "" ? modelData.rich : modelData.found ?? ""
                                                        linkColor: Theme.control
                                                        color: modelData.review ? Theme.change : Theme.faint
                                                        font.pixelSize: Theme.text_xs
                                                        onLinkActivated: link => app.get_program(link)

                                                        HoverHandler {
                                                            cursorShape: parent.hoveredLink !== "" ? Qt.PointingHandCursor : Qt.ArrowCursor
                                                        }
                                                    }

                                                    // What pairing the lines by meaning gave the sync, under its line.
                                                    UiText {
                                                        id: syncMeaningText

                                                        objectName: "syncMeaning"
                                                        Layout.fillWidth: true
                                                        Layout.maximumWidth: implicitWidth
                                                        wrapMode: Text.WordWrap
                                                        elide: Text.ElideNone
                                                        visible: (modelData.meaning ?? "") !== ""
                                                        text: modelData.meaning ?? ""
                                                        color: modelData.meaningTone === "danger" ? Theme.drop : modelData.meaningTone === "faint" ? Theme.faint : Theme.ink
                                                        font.pixelSize: Theme.text_xs
                                                    }
                                                }

                                                Item {
                                                    Layout.fillWidth: true
                                                }
                                            }
                                        }

                                        UiText {
                                            objectName: "fileReference_" + file.index
                                            width: plans.width
                                            wrapMode: Text.WordWrap
                                            elide: Text.ElideNone
                                            visible: (file.modelData.reference ?? "") !== ""
                                            text: file.modelData.reference ?? ""
                                            color: Theme.faint
                                            font.pixelSize: Theme.text_xs
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            WidthSplit {
                objectName: "subtitleFileDivider"
                x: listColumn.x + Theme.space_md + Theme.row_md + Theme.space_md + place.fileWidth
                y: listColumn.y + headings.y
                height: headings.height
                name: Strings.t("subtitles.list.file_divider")
                value: place.fileWidth
                onAdjusted: width => place.chosenFile = place.clampColumn(width, place.nowWidth)
                onCommitted: app.save_subtitles_columns(place.chosenFile, place.chosenNow)
            }

            WidthSplit {
                objectName: "subtitleNowDivider"
                x: listColumn.x + Theme.space_md + Theme.row_md + Theme.space_md + place.fileWidth + Theme.space_md + place.nowWidth
                y: listColumn.y + headings.y
                height: headings.height
                name: Strings.t("subtitles.list.now_divider")
                value: place.nowWidth
                onAdjusted: width => place.chosenNow = place.clampColumn(width, place.fileWidth)
                onCommitted: app.save_subtitles_columns(place.chosenFile, place.chosenNow)
            }
        }
    }
}
