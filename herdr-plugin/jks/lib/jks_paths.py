import os


def home():
    return os.environ.get("JKS_HOME") or os.path.expanduser("~/.local/share/jks")


def project_dir(project):
    """$JKS_HOME/projects/<project> when the project keeps its jks files outside its repository, else None."""
    if not project:
        return None
    d = os.path.join(home(), "projects", project)
    return d if os.path.isdir(d) else None


def ticket_file(project, task, repo_dir=None):
    if not task:
        return None
    d = project_dir(project)
    if d:
        return os.path.join(d, "tasks", task, "task.json")
    return os.path.join(repo_dir, ".jks", "tasks", task, "task.json") if repo_dir else None
