"""Temporary project folders for the loopback demo."""


def create_projects(root):
    for project in ("Ridgeline", "Field Notes", "Website"):
        path = root / project
        path.mkdir(parents=True)
        (path / "sample.txt").write_text(f"Hello from {project}!\n")
