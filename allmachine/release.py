"""The server's own version: the dashboard, the manager and the desktop image.

The client package has a separate version in updates.py, so a release that
only changes the server does not offer every client an update. Both follow the
same policy: a new feature raises the middle number, a bug fix or a slight
change to an existing feature raises the last.
"""

SERVER_VERSION = "0.9.0"
# Newest first. The first entry matches SERVER_VERSION.
SERVER_CHANGES = (
    (
        "0.9.0",
        (
            "A cloud desktop at the Development level can redeploy the dashboard from a commit with allmachine admin deploy, on hosts that opt in with SELF_DEPLOY_SOURCE.",
            "A deployment backs up the running release first and puts it back if the new one does not start.",
        ),
    ),
    (
        "0.8.0",
        (
            "A cloud desktop can be allowed to manage Allmachine with allmachine admin, up to a level chosen under Edit: read only, cloud desktops, machines or full administration.",
            "The Development level also lets the desktop sign a browser in to the dashboard with a single-use link.",
            "Changes made from a cloud desktop are recorded and shown under Edit on its card.",
        ),
    ),
    (
        "0.7.3",
        (
            "The server has the panel at the top of the home page, with its status, version and usage, instead of a card among the machines.",
            "The server’s desktops are now called cloud desktops.",
            "The dashboard no longer says worker: machines either allow agent commands or do not.",
        ),
    ),
    (
        "0.7.2",
        (
            "One list of apps per desktop. The Software app installs and removes catalog apps such as Blender or Chrome as well as Ubuntu packages, and the dashboard mirrors it.",
            "The dashboard’s app chooser lists packages installed from inside the desktop next to the catalog.",
        ),
    ),
    (
        "0.7.1",
        (
            "Creating, recreating and updating desktops works again while a desktop is running. The manager mistook a running desktop for a second dashboard and refused.",
        ),
    ),
    (
        "0.7.0",
        (
            "Desktops can have a Software app: search Ubuntu's packages, install, remove and update them without recreating the desktop.",
            "Packages added that way are kept when the desktop is recreated. Administrators allow it per desktop under Edit.",
            "The remote desktop viewer has a Trackpad mode, on by default on phones and tablets.",
            "What’s new in the header lists server and client changes; a dot marks a release you have not opened yet.",
            "Requesting a client update from a machine’s card says what the update brings.",
            "The server has its own version, separate from the client's.",
        ),
    ),
)
