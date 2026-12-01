import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// The Review screen: the place list on the left, in the library's column, and one file's finished subtitle on the
// right: the header with its place actions, the quality strip, the filters, the edits that no longer fit, the lines,
// and the keys. `app.review` builds all of it and carries out every action; this only draws and passes keys on.
Item {
    id: screen

    readonly property var review: app.review
    // Built only while the screen shows.
    readonly property var view: visible ? review.view : ({})
    readonly property var rows: view.rows ?? []
    property bool unfitShown: false
    property string note: ""

    objectName: "reviewScreen"

    Connections {
        target: screen.review

        function onLine_asked(line) {
            lines.show(line)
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
                    text: Strings.t("review.places")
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
                                color: Theme.faint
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

            ColumnLayout {
                anchors.fill: parent
                anchors.topMargin: Theme.space_lg
                spacing: Theme.space_md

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
                                visible: (screen.view.head ?? {}).waits ?? false
                                text: Strings.t("review.waiting")
                                color: Theme.change
                                font.pixelSize: Theme.text_sm
                            }
                        }

                        UiText {
                            Layout.fillWidth: true
                            text: (screen.view.head ?? {}).line ?? ""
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
                }

                ActionMenu {
                    id: fixMenu

                    objectName: "fixTimingMenu"
                    actions: [
                        {"key": "file", "text": Strings.t("review.fix.file"), "enabled": true},
                        {"key": "place", "text": Strings.t("review.fix.place"), "enabled": true}
                    ]
                    onPicked: key => screen.note = screen.review.fix_timing(key === "place")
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
                    onPicked: key => screen.note = screen.review.save_new_file(key === "place")
                }

                UiText {
                    objectName: "reviewNote"
                    Layout.leftMargin: Theme.space_xl
                    visible: screen.note !== ""
                    text: screen.note
                    color: Theme.muted
                    font.pixelSize: Theme.text_sm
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
