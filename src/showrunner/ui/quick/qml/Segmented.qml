import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Showrunner

// A choice of a few values as one row of segments; each entry of `model` has a `key`, a `label` and, when the label
// does not explain itself, a `tip` shown on hover. An entry with `enabled` false is drawn greyed and cannot be picked,
// but stays hoverable so its tip says why; it still shows as chosen when it is the current value; one with a `get`
// (a program's id) asks for that program when clicked. Left and Right move
// the choice while a segment has focus, past greyed entries. A `count` is said after the label in the change colour.
// `name` names the group for screen readers.
Rectangle {
    id: group

    property var model: []
    property string current
    property string name: ""

    signal picked(string key)
    signal getAsked(string program)

    // Segments share the width evenly, so every one gets room for the longest label; without this a group that
    // does not fill its row has no width and its segments draw over one another.
    implicitWidth: {
        let widest = 0
        for (let i = 0; i < row.children.length; i++)
            widest = Math.max(widest, row.children[i].implicitContentWidth ?? 0)
        const count = model.length
        return count * (widest + 2 * Theme.space_md) + (count - 1) * row.spacing + 2 * row.anchors.margins
    }
    implicitHeight: Theme.row_lg
    radius: Theme.radius_md
    color: Theme.well
    border.width: Theme.stroke
    border.color: Theme.line
    Accessible.role: Accessible.Grouping
    Accessible.name: name

    function step(by) {
        const at = model.findIndex(entry => entry.key === current)
        let next = at + by
        while (next >= 0 && next < model.length && model[next].enabled === false)
            next += by
        if (next >= 0 && next < model.length) {
            picked(model[next].key)
            row.children[next].forceActiveFocus()
        }
    }

    RowLayout {
        id: row

        anchors.fill: parent
        anchors.margins: Theme.space_xs + Theme.stroke
        spacing: Theme.space_xs

        Repeater {
            model: group.model

            delegate: AbstractButton {
                id: segment

                required property var modelData
                readonly property bool chosen: modelData.key === group.current
                // Not `enabled`: a disabled item gets no hover, so its tip could not say why it is greyed.
                readonly property bool available: modelData.enabled ?? true

                objectName: "segment_" + modelData.key
                Layout.fillWidth: true
                Layout.fillHeight: true
                // Equal preferred widths split the row evenly, whatever each label's length.
                Layout.preferredWidth: 1
                text: modelData.label
                hoverEnabled: true
                focusPolicy: Qt.StrongFocus
                checkable: available
                checked: chosen
                Accessible.role: Accessible.RadioButton
                Accessible.name: text
                Accessible.checked: chosen
                Accessible.description: modelData.tip ?? ""
                onClicked: {
                    if (available)
                        group.picked(modelData.key)
                    else if (modelData.get)
                        group.getAsked(modelData.get)
                }
                Keys.onLeftPressed: group.step(-1)
                Keys.onRightPressed: group.step(1)

                background: Rectangle {
                    radius: Theme.radius_md - Theme.space_xs
                    color: segment.chosen ? Theme.panel_3 : segment.hovered && segment.available ? Theme.panel_2
                                                                                   : "transparent"
                    border.width: segment.visualFocus ? Theme.stroke : 0
                    border.color: Theme.control
                }

                Tip {
                    visible: segment.hovered && (segment.modelData.tip ?? "") !== ""
                    text: segment.modelData.tip ?? ""
                }

                contentItem: Item {
                    implicitWidth: said.implicitWidth
                    implicitHeight: said.implicitHeight

                    Row {
                        id: said

                        anchors.centerIn: parent
                        spacing: Theme.space_sm

                        UiText {
                            // A label wider than its segment elides, as a name given by the user may be.
                            width: Math.min(implicitWidth, segment.availableWidth - (count.visible ? count.width + said.spacing : 0))
                            text: segment.text
                            elide: Text.ElideRight
                            color: !segment.available ? Theme.faint : segment.chosen ? Theme.ink : Theme.muted
                            font.weight: segment.chosen ? Font.DemiBold : Font.Normal
                        }

                        UiText {
                            id: count

                            visible: text !== ""
                            text: segment.modelData.count ?? ""
                            color: Theme.change
                        }
                    }
                }
            }
        }
    }
}
