import QtQuick
import QtQuick.Layouts
import Showrunner

// The app name, the profile pill, the Home button and the Review tab, the search field in the middle, the drawer and
// settings buttons, the change count and the way to Preview.
Item {
    id: bar

    property bool drawerOpen: false
    property bool reviewShown: false
    property alias search: search

    signal drawerToggled()
    signal previewAsked()
    signal reviewToggled()
    signal homeAsked()
    signal settingsAsked()

    implicitHeight: Theme.top_bar

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: Theme.space_lg + Theme.space_xs
        anchors.rightMargin: Theme.space_md + Theme.space_xs
        spacing: Theme.space_lg

        Row {
            spacing: Theme.space_md

            // The app icon itself, the same drawing as the window's, which has its own colours in both themes.
            Image {
                objectName: "appIcon"
                anchors.verticalCenter: parent.verticalCenter
                width: Theme.icon_lg
                height: Theme.icon_lg
                sourceSize: Qt.size(Theme.icon_lg, Theme.icon_lg)
                source: Qt.resolvedUrl("../../resources/icon.svg")
                // The app name beside it names it.
                Accessible.ignored: true
            }

            UiText {
                anchors.verticalCenter: parent.verticalCenter
                text: Strings.t("app.name")
                font.pixelSize: Theme.text_lg
                font.weight: Font.Bold
            }
        }

        ProfilePill {}

        // Home over the open library: nothing is closed, and a click on a row of the library comes back.
        IconButton {
            objectName: "homeButton"
            visible: app.loaded
            enabled: !app.home_shown || bar.reviewShown
            iconName: "home"
            label: Strings.t("workspace.home")
            tip: Strings.t("workspace.home_tip")
            onClicked: {
                bar.homeAsked()
                app.go_home()
            }
        }

        // The Review screen's tab: the finished subtitles' lines, their fixes and approval.
        ActionButton {
            objectName: "reviewTab"
            visible: app.loaded
            enabled: app.has_batch
            kind: bar.reviewShown ? "outline" : "ghost"
            iconName: "eye"
            text: Strings.t("review.tab")
            // The files that wait for approval; gone when none waits. With some waiting, the tab opens on the first.
            badge: app.review.waiting_count > 0 ? Strings.f("review.tab_waiting", {"count": app.review.waiting_count}) : ""
            Accessible.description: app.review.waiting_count > 0
                ? Strings.f("review.tab_waiting_tip", {"count": app.review.waiting_count}) : ""
            onClicked: {
                if (!bar.reviewShown && app.review.waiting_count > 0)
                    app.review.open_waiting()
                else
                    bar.reviewToggled()
            }
        }

        Item {
            Layout.fillWidth: true
        }

        Item {
            Layout.fillWidth: true
        }

        // Before the icons, so it takes room from the spacer when it shows and the icons stay put.
        UiText {
            objectName: "planning"
            visible: app.planning && !app.jobs.running
            text: Strings.t("top.planning")
            color: Theme.faint
            font.pixelSize: Theme.text_sm
        }

        IconButton {
            iconName: "panel_bottom"
            label: Strings.t("top.drawer")
            tip: Strings.t("tip.top_drawer")
            active: bar.drawerOpen
            onClicked: bar.drawerToggled()
        }

        IconButton {
            objectName: "settingsButton"
            iconName: "sliders"
            label: Strings.t("top.settings")
            tip: Strings.t("tip.top_settings")
            onClicked: bar.settingsAsked()
        }

        UiText {
            visible: !app.jobs.running
            text: app.change_text
            color: Theme.muted
            font.pixelSize: Theme.text_md
        }

        ActionButton {
            visible: !app.jobs.running
            text: app.change_count > 0 ? Strings.t("top.preview_apply") : Strings.t("top.preview")
            kind: app.change_count > 0 ? "primary" : "outline"
            iconName: app.change_count > 0 ? "arrow" : ""
            enabled: app.has_batch
            onClicked: bar.previewAsked()
        }

        Rectangle {
            objectName: "jobProgress"
            visible: app.jobs.running
            implicitWidth: progress.implicitWidth + 2 * Theme.space_lg
            implicitHeight: Theme.row_md
            radius: Theme.radius_md
            color: Theme.panel
            border.width: Theme.stroke
            border.color: Theme.line_strong

            RowLayout {
                id: progress

                anchors.centerIn: parent
                spacing: Theme.space_md

                Icon {
                    name: "resume"
                    color: Theme.control
                }

                UiText {
                    text: Strings.t("top.applying")
                    font.weight: Font.DemiBold
                }

                UiText {
                    text: app.jobs.count
                    color: Theme.muted
                }

                ProgressLine {
                    Layout.preferredWidth: Theme.progress_width
                    value: app.jobs.fraction
                }
            }
        }

        ActionButton {
            visible: app.jobs.running
            kind: "outline"
            text: Strings.t("jobs.cancel")
            onClicked: app.jobs.cancel()
        }
    }

    // The command palette's field: it finds files, tracks, tokens and actions. The library has its own filter.
    FindField {
        id: search

        objectName: "paletteField"
        anchors.centerIn: parent
        width: Theme.search_width
        placeholderText: Strings.t("top.search")
        hint: Strings.t("top.search_key")
        text: app.palette_query
        onTextEdited: app.palette_query = text
        onActiveFocusChanged: activeFocus ? finder.open() : finder.close()
        Keys.onDownPressed: finder.move(1)
        Keys.onUpPressed: finder.move(-1)
        Keys.onReturnPressed: finder.run(finder.current)
        Keys.onEnterPressed: finder.run(finder.current)
        Keys.onEscapePressed: {
            app.palette_query = ""
            focus = false
        }
    }

    CommandPalette {
        id: finder

        field: search
    }
}
