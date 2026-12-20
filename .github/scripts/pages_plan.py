"""Fail-closed selector for shared Pages releases."""
import argparse
import os
import sys
import shutil
import tarfile
import tempfile
from pathlib import Path
import unittest

PROJECTS = ("wealth-calculator", "portfolio", "ferry-dashboard")
DOCS = {f"tools/{project}/{doc}" for project in PROJECTS for doc in ("README.md","AGENTS.md")}
SHARED = {".github/workflows/pages.yml", ".github/scripts/pages_plan.py"}

def select(paths, *, force=False):
    if force:
        return True, True, True
    paths = [p for p in paths if p not in DOCS]
    a,b,c=(any(p.startswith(f"tools/{project}/") for p in paths) for project in PROJECTS)
    return (True, True, True) if not (a or b or c) and any(p in SHARED for p in paths) else (a,b,c)

def restore(archive, dest, projects):
    """Reuse only the last successful public deployment, never source/PR artifacts."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with tarfile.open(archive) as tar:
            if any(not (m.isfile() or m.isdir()) for m in tar.getmembers()):
                raise ValueError("Unexpected link or special file in Pages archive")
            tar.extractall(root, filter="data")
        for project in projects:
            if project not in PROJECTS or not (root/project/"index.html").is_file():
                raise ValueError(f"Missing or invalid published project: {project}")
            shutil.copytree(root/project, dest/project)

class Tests(unittest.TestCase):
    def test_isolated_projects(self):
        for i,p in enumerate(PROJECTS):
            self.assertEqual(select([f"tools/{p}/site/index.html"]),tuple(j==i for j in range(3)))
        self.assertEqual(select(["tools/portfolio/tests/browser.py"]),(False,True,False))
        self.assertEqual(select(["tools/wealth-calculator/browser.test.mjs"]),(True,False,False))
    def test_shared_with_project_change(self):
        self.assertEqual(select([*SHARED, "tools/ferry-dashboard/site/sw.js"]),(False,False,True))
    def test_restore_preserves_unchanged_bytes(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)
            source=root/"source"
            for project in PROJECTS:
                folder=source/project
                folder.mkdir(parents=True)
                (folder/"index.html").write_bytes(project.encode())
                (folder/"release.json").write_bytes(b"original-release")
            archive=root/"pages.tar"
            with tarfile.open(archive,"w") as tar:
                tar.add(source,arcname=".")
            dest=root/"dist"
            restore(archive,dest,PROJECTS[:2])
            for project in PROJECTS[:2]:
                self.assertEqual((dest/project/"release.json").read_bytes(),b"original-release")
                self.assertEqual((dest/project/"index.html").read_bytes(),project.encode())
            self.assertFalse((dest/PROJECTS[2]).exists())
    def test_unrelated_and_docs(self):
        self.assertEqual(select(["tools/insider-cronjob/pom.xml","tools/ibkr-trader/a","PROGRESS.md",*DOCS]),(False,False,False))
    def test_shared_and_unknown(self):
        for p in SHARED:
            self.assertEqual(select([p]),(True,True,True))
        self.assertEqual(select([],force=True),(True,True,True))
        self.assertEqual(select([]),(False,False,False))
    def test_accumulated_and_deletions(self):
        self.assertEqual(select(["tools/portfolio/site/index.html","tools/wealth-calculator/site/model.mjs"]),(True,True,False))
        self.assertEqual(select(["tools/portfolio/site/deleted.js"]),(False,True,False))
        self.assertEqual(select(["tools/ferry-dashboard-backup/a"]),(False,False,False))
    def test_no_ferry_schedule(self):
        self.assertEqual(select([]),(False,False,False))

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--self-test",action="store_true")
    parser.add_argument("--force",action="store_true")
    parser.add_argument("--restore",type=Path)
    parser.add_argument("--dest",type=Path,default=Path("dist"))
    parser.add_argument("--projects",nargs="*",choices=PROJECTS)
    args=parser.parse_args()
    if args.self_test:
        unittest.main(argv=[sys.argv[0]])
    elif args.restore:
        restore(args.restore,args.dest,args.projects)
    else:
        paths=sys.stdin.buffer.read().decode("utf-8",errors="surrogateescape").split("\0")
        wealth,portfolio,ferry=select(paths,force=args.force)
        outputs={"wealth":str(wealth).lower(),"portfolio":str(portfolio).lower(),"ferry":str(ferry).lower(),"needed":str(wealth or portfolio or ferry).lower()}
        with open(os.environ["GITHUB_OUTPUT"],"a") as out:
            for k,v in outputs.items():
                print(f"{k}={v}",file=out)
        print("Selected regression suites:",outputs)
