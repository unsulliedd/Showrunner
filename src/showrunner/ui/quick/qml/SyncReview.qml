import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// Review's Sync view: one card per file whose sync needs review or was shifted, its stretches as rows, and under the
// chosen one the strip of its voice and lines. `app.review.sync` builds all of it and carries out every action; this
// only draws.
ColumnLayout {
    id: pane

    required property var sync
    readonly property var view: visible ? sync.view : ({})
    readonly property var cards: view.cards ?? []
    readonly property bool locked: view.locked ?? false
    // The columns give way together in a narrow window, so they stay under one another.
    readonly property real part: Math.max(0.75, Math.min(1, (list.width - Theme.sync_rest_width)
        / (Theme.sync_time_width + Theme.sync_lines_width + Theme.sync_off_width)))
    readonly property var tones: ({"ink": Theme.ink, "change": Theme.change, "add": Theme.add})

    objectName: "syncReview"
    spacing: Theme.space_md

    // The chosen stretch comes into view, as F7 goes on.
    onCardsChanged: {
        const at = cards.findIndex(card => card.rows.some(row => row.selected))
        if (at >= 0)
            list.positionViewAtIndex(at, ListView.Contain)
    }

    RowLayout {
        Layout.fillWidth: true
        Layout.leftMargin: Theme.space_xl
        Layout.rightMargin: Theme.space_xl
        spacing: Theme.space_md

        ColumnLayout {
            Layout.fillWidth: true
            spacing: 0

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.space_md

                UiText {
                    objectName: "syncTitle"
                    Layout.fillWidth: true
                    Layout.maximumWidth: implicitWidth
                    text: pane.view.title ?? ""
                    font.pixelSize: Theme.text_xl
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }

                HelpTip {
                    topic: "review_sync"
                }

                Item {
                    Layout.fillWidth: true
                }
            }

            Flow {
                Layout.fillWidth: true
                spacing: Theme.space_xs

                UiText {
                    objectName: "syncNeed"
                    visible: text !== ""
                    text: pane.view.need ?? ""
                    color: Theme.change
                    font.pixelSize: Theme.text_sm
                }

                UiText {
                    visible: (pane.view.need ?? "") !== "" && (pane.view.line ?? "") !== ""
                    text: Strings.t("status.separator")
                    color: Theme.muted
                    font.pixelSize: Theme.text_sm
                }

                UiText {
                    visible: text !== ""
                    text: pane.view.line ?? ""
                    color: Theme.muted
                    font.pixelSize: Theme.text_sm
                }
            }
        }

        Segmented {
            objectName: "syncSwitch"
            Layout.alignment: Qt.AlignTop
            Layout.preferredHeight: Theme.row_md
            name: Strings.t("review.mode")
            model: pane.view.switch ?? []
            current: pane.view.mode ?? ""
            onPicked: key => pane.sync.pick(key)
        }

        ActionButton {
            id: acceptButton

            objectName: "syncAcceptMenuButton"
            Layout.alignment: Qt.AlignTop
            visible: pane.cards.length > 0
            enabled: pane.view.can_accept ?? false
            text: Strings.t("review.sync.accept_menu")
            iconName: "down"
            iconAfter: true
            onClicked: acceptMenu.popup(acceptButton, 0, acceptButton.height)
        }

        ActionButton {
            id: shiftButton

            objectName: "syncShiftMenuButton"
            Layout.alignment: Qt.AlignTop
            visible: pane.cards.length > 0
            enabled: pane.view.can_shift ?? false
            kind: "primary"
            text: Strings.t("review.sync.shift_every")
            iconName: "down"
            iconAfter: true
            // Its right edge under the button's, so it stays in the window.
            onClicked: shiftMenu.popup(shiftButton, shiftButton.width - shiftMenu.width, shiftButton.height)
        }

        ActionMenu {
            id: acceptMenu

            objectName: "syncAcceptMenu"
            actions: pane.view.accept_menu ?? []
            onPicked: key => pane.sync.accept_every(key === "place")
        }

        ActionMenu {
            id: shiftMenu

            objectName: "syncShiftMenu"
            actions: pane.view.shift_menu ?? []
            onPicked: key => pane.sync.shift_every(key === "place")
        }
    }

    // What the last action on several stretches did, or that nothing needs review: boxed, as approval's note.
    Rectangle {
        Layout.fillWidth: true
        Layout.leftMargin: Theme.space_xl
        Layout.rightMargin: Theme.space_xl
        Layout.maximumWidth: noteText.implicitWidth + 2 * Theme.space_lg
        readonly property string said: [pane.view.note ?? "", pane.view.empty ?? ""].filter(text => text !== "").join(" ")
        visible: said !== ""
        implicitHeight: noteText.implicitHeight + 2 * Theme.space_md
        radius: Theme.radius_md
        color: Theme.panel_3
        border.width: Theme.stroke
        border.color: Theme.line_strong

        UiText {
            id: noteText

            objectName: "syncNote"
            anchors.fill: parent
            anchors.leftMargin: Theme.space_lg
            anchors.rightMargin: Theme.space_lg
            verticalAlignment: Text.AlignVCenter
            text: parent.said
            wrapMode: Text.WordWrap
        }
    }

    ListView {
        id: list

        objectName: "syncCards"
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.leftMargin: Theme.space_xl
        Layout.rightMargin: Theme.space_md
        clip: true
        spacing: Theme.space_md
        // A count, not the cards: a new list after each action would send the view back to the top.
        model: pane.cards.length
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: Scroller {}

        delegate: Rectangle {
            id: card

            required property int index
            readonly property var modelData: pane.cards[index] ?? ({"rows": []})
            readonly property bool free: !pane.locked && !(modelData.busy ?? false)

            width: list.width - Theme.space_lg  // less the scroll bar
            implicitHeight: content.implicitHeight + 2 * Theme.stroke
            radius: Theme.radius_md
            color: "transparent"
            border.width: Theme.stroke
            border.color: Theme.line

            ColumnLayout {
                id: content

                anchors.fill: parent
                anchors.margins: Theme.stroke
                spacing: 0

                RowLayout {
                    Layout.fillWidth: true
                    Layout.minimumHeight: Theme.row_lg + Theme.space_sm
                    Layout.leftMargin: Theme.space_lg
                    Layout.rightMargin: Theme.space_md
                    spacing: Theme.space_sm

                    UiText {
                        Layout.maximumWidth: content.width / 2
                        text: card.modelData.title ?? ""
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }

                    UiText {
                        text: card.modelData.language ?? ""
                        color: Theme.muted
                    }

                    // What the sync did, or that it is fine now, then the shifts: one text, so it wraps as one.
                    UiText {
                        objectName: "syncCardLine"
                        Layout.fillWidth: true
                        textFormat: Text.StyledText
                        text: [
                            card.modelData.moved ?? "",
                            card.modelData.fine ? "<font color='" + Theme.add + "'>" + card.modelData.fine + "</font>" : "",
                            card.modelData.line ?? ""
                        ].filter(part => part !== "").map(part => Strings.t("status.separator") + " " + part).join(" ")
                        color: Theme.muted
                        font.pixelSize: Theme.text_sm
                        wrapMode: Text.WordWrap
                    }

                    ActionButton {
                        objectName: "syncShowFile"
                        visible: card.modelData.show ?? false
                        kind: "ghost"
                        size: Theme.row_sm
                        text: Strings.t("review.sync.show_lines")
                        onClicked: pane.sync.show_lines(card.modelData.key, "whole")
                    }

                    ActionButton {
                        objectName: "syncAccept"
                        visible: card.modelData.accept ?? false
                        enabled: card.free
                        kind: "ghost"
                        size: Theme.row_sm
                        text: Strings.t("review.sync.accept_file")
                        Accessible.description: Strings.t("preview.sync.accept_tip")
                        onClicked: pane.sync.accept(card.modelData.key)

                        Tip {
                            visible: parent.hovered
                            text: Strings.t("preview.sync.accept_tip")
                        }
                    }
                }

                Repeater {
                    model: card.modelData.rows.length

                    delegate: Rectangle {
                        id: stretch

                        required property int index
                        readonly property var modelData: card.modelData.rows[index] ?? ({})
                        readonly property bool whole: modelData.kind === "whole"
                        readonly property bool chosen: modelData.selected ?? false
                        readonly property var strip: chosen ? (pane.view.strip ?? ({})) : ({})

                        objectName: "syncRow"
                        Layout.fillWidth: true
                        implicitHeight: body.implicitHeight + Theme.stroke
                        color: chosen ? Theme.select : "transparent"
                        activeFocusOnTab: !whole
                        Accessible.role: whole ? Accessible.StaticText : Accessible.Button
                        Accessible.name: [modelData.time, modelData.lines, modelData.off, modelData.why].join(" ")
                        Accessible.onPressAction: if (!whole) pane.sync.select(card.modelData.key, modelData.id)
                        Keys.onReturnPressed: if (!whole) pane.sync.select(card.modelData.key, modelData.id)
                        Keys.onSpacePressed: if (!whole) pane.sync.select(card.modelData.key, modelData.id)

                        Rectangle {
                            width: parent.width
                            height: Theme.stroke
                            color: stretch.activeFocus ? Theme.control : Theme.line
                        }

                        MouseArea {
                            anchors.fill: parent
                            enabled: !stretch.whole
                            cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                            onClicked: pane.sync.select(card.modelData.key, stretch.modelData.id)
                        }

                        ColumnLayout {
                            id: body

                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: parent.top
                            anchors.topMargin: Theme.stroke
                            spacing: 0

                            RowLayout {
                                Layout.fillWidth: true
                                Layout.minimumHeight: Theme.row_lg + Theme.space_sm
                                Layout.leftMargin: Theme.space_lg
                                Layout.rightMargin: Theme.space_md
                                spacing: Theme.space_md

                                UiText {
                                    Layout.preferredWidth: Theme.sync_time_width * pane.part
                                    Layout.minimumWidth: Layout.preferredWidth
                                    elide: Text.ElideRight
                                    text: stretch.modelData.time ?? ""
                                }

                                UiText {
                                    Layout.preferredWidth: Theme.sync_lines_width * pane.part
                                    Layout.minimumWidth: Layout.preferredWidth
                                    elide: Text.ElideRight
                                    text: stretch.modelData.lines ?? ""
                                    color: Theme.muted
                                }

                                UiText {
                                    objectName: "syncOff"
                                    Layout.preferredWidth: Theme.sync_off_width * pane.part
                                    Layout.minimumWidth: Layout.preferredWidth
                                    elide: Text.ElideRight
                                    text: stretch.modelData.off ?? ""
                                    color: pane.tones[stretch.modelData.tone] ?? Theme.ink
                                }

                                UiText {
                                    Layout.fillWidth: true
                                    Layout.topMargin: Theme.space_sm
                                    Layout.bottomMargin: Theme.space_sm
                                    text: stretch.modelData.why ?? ""
                                    color: Theme.muted
                                    wrapMode: Text.WordWrap
                                }

                                ActionButton {
                                    objectName: "syncShowLines"
                                    visible: !stretch.whole
                                    kind: "ghost"
                                    size: Theme.row_sm
                                    text: Strings.t("review.sync.show_lines")
                                    onClicked: pane.sync.show_lines(card.modelData.key, stretch.modelData.id)
                                }

                                // The tip hangs on a wrapper: a disabled button gets no hover.
                                Item {
                                    visible: (stretch.modelData.action ?? "") !== ""
                                    implicitWidth: actButton.implicitWidth
                                    implicitHeight: actButton.implicitHeight

                                    HoverHandler {
                                        id: actHover
                                    }

                                    Tip {
                                        visible: actHover.hovered && text !== ""
                                        text: pane.locked ? Strings.t("review.sync.locked_tip") : (stretch.modelData.tip ?? "")
                                    }

                                    ActionButton {
                                        id: actButton

                                        objectName: "syncAct"
                                        enabled: card.free && (stretch.modelData.can ?? false)
                                        size: Theme.row_sm
                                        text: stretch.modelData.action ?? ""
                                        onClicked: pane.sync.act(card.modelData.key, stretch.modelData.id)
                                    }
                                }
                            }

                            // The voice, the lines now and the lines shifted, over the stretch's first seconds.
                            Rectangle {
                                objectName: "syncStrip"
                                Layout.fillWidth: true
                                Layout.leftMargin: Theme.space_lg
                                Layout.rightMargin: Theme.space_md
                                Layout.bottomMargin: Theme.space_md
                                visible: (stretch.strip.rows ?? []).length > 0
                                implicitHeight: strip.implicitHeight + 2 * Theme.space_md
                                radius: Theme.radius_md
                                color: Theme.well
                                border.width: Theme.stroke
                                border.color: Theme.line

                                ColumnLayout {
                                    id: strip

                                    anchors.fill: parent
                                    anchors.margins: Theme.space_md
                                    spacing: Theme.space_md

                                    Repeater {
                                        model: stretch.strip.rows ?? []

                                        delegate: RowLayout {
                                            id: track

                                            required property var modelData
                                            readonly property color ink: modelData.tone === "voice" ? Theme.muted
                                                                         : modelData.tone === "now" ? Theme.change : Theme.add

                                            Layout.fillWidth: true
                                            spacing: 0

                                            UiText {
                                                Layout.preferredWidth: Theme.sync_strip_label_width
                                                text: track.modelData.label
                                                color: track.ink
                                                font.pixelSize: Theme.text_sm
                                            }

                                            Item {
                                                id: blocks

                                                Layout.fillWidth: true
                                                implicitHeight: Theme.sync_strip_row

                                                Repeater {
                                                    model: track.modelData.blocks

                                                    delegate: Rectangle {
                                                        required property var modelData

                                                        x: modelData[0] * blocks.width
                                                        width: Math.max(Theme.stroke, modelData[1] * blocks.width)
                                                        height: blocks.height
                                                        radius: Theme.radius_sm
                                                        color: track.modelData.tone === "voice" ? Theme.line_strong
                                                             : track.modelData.tone === "now" ? Theme.change_soft : Theme.add_soft
                                                        border.width: track.modelData.tone === "voice" ? 0 : Theme.stroke
                                                        border.color: track.ink
                                                    }
                                                }
                                            }
                                        }
                                    }

                                    RowLayout {
                                        Layout.fillWidth: true
                                        Layout.leftMargin: Theme.sync_strip_label_width

                                        UiText {
                                            text: stretch.strip.start ?? ""
                                            color: Theme.faint
                                            font.pixelSize: Theme.text_xs
                                        }

                                        UiText {
                                            Layout.fillWidth: true
                                            horizontalAlignment: Text.AlignHCenter
                                            text: stretch.strip.caption ?? ""
                                            color: Theme.faint
                                            font.pixelSize: Theme.text_xs
                                        }

                                        UiText {
                                            text: stretch.strip.end ?? ""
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
        }
    }

    UiText {
        Layout.fillWidth: true
        Layout.leftMargin: Theme.space_xl
        Layout.rightMargin: Theme.space_xl
        Layout.bottomMargin: Theme.space_md
        visible: text !== ""
        text: pane.view.foot ?? ""
        color: Theme.faint
        font.pixelSize: Theme.text_xs
        wrapMode: Text.WordWrap
    }
}
