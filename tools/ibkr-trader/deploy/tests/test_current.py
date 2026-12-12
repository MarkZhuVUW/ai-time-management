import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('check_current',Path(__file__).parents[1]/'check_current.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


class CurrentProjectTests(unittest.TestCase):
    def reader(self, project='c'*40, workflow='d'*40):
        def read(path):
            if '/git/ref/' in path:return {'object':{'sha':'b'*40}}
            old=path.endswith('a'*40)
            if '/contents/tools?' in path:
                return [{'name':'ibkr-trader','type':'dir','sha':'c'*40 if old else project}]
            return {'sha':'d'*40 if old else workflow}
        return read

    def test_unrelated_master_commit_keeps_tested_project_deployable(self):
        self.assertEqual(module.check('owner/repo','a'*40,self.reader()),'b'*40)

    def test_new_project_or_workflow_rejects_obsolete_artifact(self):
        for args in ({'project':'e'*40},{'workflow':'e'*40}):
            with self.assertRaises(RuntimeError):module.check('owner/repo','a'*40,self.reader(**args))

    def test_exact_head_and_malformed_or_missing_identities(self):
        self.assertEqual(module.check('owner/repo','a'*40,lambda _: {'object':{'sha':'a'*40}}),'a'*40)
        with self.assertRaises(ValueError):module.check('owner/repo','not-sha',self.reader())
        with self.assertRaises(ValueError):module.check('owner/repo','a'*40,self.reader(project='broken'))
