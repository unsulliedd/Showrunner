import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// Preview: the run's changes grouped by kind, each with a tick box, what stays as it is, and the one Apply button;
// beside them one card per file with its own tick box, filtered to all or those that need a look.
Item {
    id: place

    readonly property var preview: app.preview
    // The files opened by hand, by path, so a card stays open when the plan is rebuilt around it.
    property var opened: ({})

    objectName: "previewPlace"

    RowLayout {
        anchors.fill: parent
        spacing: 0

        ScrollPane {
            Layout.preferredWidth: Theme.inspector_width + Theme.space_xl
            Layout.fillHeight: true
            contentWidth: availableWidth
            clip: true

            ColumnLayout {
                width: parent.width
                spacing: Theme.space_lg

                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.margins: Theme.space_lg
                    Layout.bottomMargin: 0
                    spacing: Theme.space_xs

                    UiText {
                        Layout.fillWidth: true
                        text: place.preview.title || ""
                        font.pixelSize: Theme.text_xl
                        font.weight: Font.Bold
                    }

                    UiText {
                        Layout.fillWidth: true
                        text: Strings.t("preview.lead")
                        color: Theme.muted
                        font.pixelSize: Theme.text_sm
                        wrapMode: Text.WordWrap
                    }
                }

                Repeater {
                    model: place.preview.groups || []

                    delegate: PreviewGroup {
                        required property var modelData

                        Layout.fillWidth: true
                        Layout.leftMargin: Theme.space_lg
                        Layout.rightMargin: Theme.space_lg
                        card: modelData
                        locked: app.locked
                    }
                }

                UiText {
                    objectName: "skipNote"
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_lg
                    Layout.rightMargin: Theme.space_lg
                    Layout.topMargin: -Theme.space_sm
                    text: Strings.t("preview.skip_note")
                    color: Theme.muted
                    font.pixelSize: Theme.text_sm
                    wrapMode: Text.WordWrap
                }

                UiText {
                    Layout.leftMargin: Theme.space_lg
                    text: Strings.t("preview.stays")
                    color: Theme.faint
                    font.pixelSize: Theme.text_xs
                    font.weight: Font.DemiBold
                    font.letterSpacing: Theme.stroke
                }

                Flow {
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_lg
                    Layout.rightMargin: Theme.space_lg
                    spacing: Theme.space_sm

                    Repeater {
                        model: place.preview.stays || []

                        delegate: Rectangle {
                            required property var modelData

                            implicitWidth: stay.implicitWidth + 2 * Theme.space_md
                            implicitHeight: Theme.pill + Theme.space_xs
                            radius: Theme.radius_sm
                            color: "transparent"
                            border.width: Theme.stroke
                            border.color: Theme.line_strong

                            UiText {
                                id: stay

                                anchors.centerIn: parent
                                text: modelData
                                color: Theme.muted
                                font.pixelSize: Theme.text_sm
                            }
                        }
                    }
                }

                UiText {
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.space_lg
                    Layout.rightMargin: Theme.space_lg
                    visible: app.apply_message !== ""
                    text: app.apply_message
                    color: Theme.change
                    font.pixelSize: Theme.text_sm
                    wrapMode: Text.WordWrap
                }

                ActionButton {
                    objectName: "applyButton"
                    Layout.fillWidth: true
                    Layout.margins: Theme.space_lg
                    Layout.topMargin: 0
                    size: Theme.row_lg
                    kind: "primary"
                    iconName: "check"
                    enabled: app.can_apply
                    text: app.applying ? Strings.t("preview.applying") : (place.preview.apply_text || "")
                    onClicked: app.apply()

                    Tip {
                        visible: parent.hovered
                        text: Strings.t("preview.apply_tip")
                    }
                }
            }
        }

        Rectangle {
            Layout.preferredWidth: Theme.stroke
            Layout.fillHeight: true
            color: Theme.line
        }

        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: Theme.space_md

            RowLayout {
                Layout.fillWidth: true
                Layout.margins: Theme.space_lg
                Layout.bottomMargin: 0
                spacing: Theme.space_sm

                Repeater {
                    model: place.preview.filters || []

                    delegate: ActionButton {
                        required property var modelData

                        objectName: "filter_" + modelData.key
                        kind: app.preview_filter === modelData.key ? "outline" : "ghost"
                        size: Theme.row_sm
                        checkable: true
                        checked: app.preview_filter === modelData.key
                        text: modelData.label + " " + modelData.count
                        onClicked: app.preview_filter = modelData.key

                        Tip {
                            visible: parent.hovered
                            text: Strings.t("preview.filter_tip." + modelData.key)
                        }
                    }
                }

                Item {
                    Layout.fillWidth: true
                }

                ActionButton {
                    id: expandAll

                    property bool open: false

                    objectName: "expandAll"

                    kind: "ghost"
                    size: Theme.row_sm
                    text: open ? Strings.t("preview.fold_all") : Strings.t("preview.expand_all")
                    // Every card follows again; a card opened or folded by hand after this keeps its own state.
                    onClicked: {
                        open = !open
                        place.opened = ({})
                    }

                    Tip {
                        visible: parent.hovered
                        text: Strings.t("preview.expand_tip")
                    }
                }
            }

            ListView {
                id: files

                objectName: "previewFiles"
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.leftMargin: Theme.space_lg
                Layout.rightMargin: Theme.space_lg
                clip: true
                spacing: Theme.space_sm
                boundsBehavior: Flickable.StopAtBounds
                // A count, not the rows: new rows of the same batch then update the cards in place, so the list
                // keeps its scroll position after a choice.
                model: (place.preview.rows || []).length
                // Another batch starts at the top, even with as many rows as the last one.
                readonly property string firstPath: (place.preview.rows || []).length > 0 ? (place.preview.rows || [])[0].path : ""
                onFirstPathChanged: positionViewAtBeginning()

                delegate: Column {
                    id: entry

                    required property int index
                    readonly property var modelData: place.preview.rows[index]

                    width: files.width
                    spacing: Theme.space_sm

                    // A season's divider above the first of its episodes: its name between two rules.
                    RowLayout {
                        objectName: "seasonDivider"
                        width: parent.width
                        height: Theme.row_sm
                        visible: entry.modelData.season !== ""
                        spacing: Theme.space_sm

                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: Theme.stroke
                            color: Theme.line
                        }

                        UiText {
                            text: entry.modelData.season
                            color: Theme.muted
                            font.pixelSize: Theme.text_xs
                            font.weight: Font.DemiBold
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: Theme.stroke
                            color: Theme.line
                        }
                    }

                    PreviewFile {
                        width: parent.width
                        file: entry.modelData
                        expanded: place.opened[entry.modelData.path] ?? expandAll.open
                        locked: app.locked
                        onToggled: {
                            const next = Object.assign({}, place.opened)
                            next[entry.modelData.path] = !expanded
                            place.opened = next
                        }
                    }
                }

                ScrollBar.vertical: Scroller {}
            }

            Placeholder {
                Layout.fillWidth: true
                Layout.fillHeight: true
                visible: files.count === 0
                title: Strings.t("preview.no_files")
            }
        }
    }
}
