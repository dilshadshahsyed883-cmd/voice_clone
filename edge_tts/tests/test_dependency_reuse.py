"""Offline deployment dependency copy regression tests."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

spec=importlib.util.spec_from_file_location("reuse_packages",Path(__file__).resolve().parents[1]/"deploy"/"reuse-packages.py")
mod=importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class DependencyReuseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name).resolve()
        self.old,self.new=root/"old",root/"new"
        self.libs=[]
        for release in (self.old,self.new):
            (release/"edge_tts").mkdir(parents=True)
            (release/"edge_tts"/"requirements.txt").write_text("fake==1\n")
            venv=release/".venv"
            (venv/"bin").mkdir(parents=True)
            (venv/"bin"/"python").symlink_to(Path(sys.executable).resolve())
            (venv/"pyvenv.cfg").write_text("version = "+".".join(str(x) for x in sys.version_info[:3])+"\ninclude-system-site-packages = false\n")
            lib=venv/"lib"/f"python{sys.version_info.major}.{sys.version_info.minor}"/"site-packages"
            lib.mkdir(parents=True)
            self.libs.append(lib)
        (self.libs[0]/"fake.py").write_text("VALUE=1\n")
        (self.libs[1]/"bootstrap.py").write_text("VALUE=0\n")
    def test_same_requirements_independent_copy(self):
        mod.reuse(self.old,self.new)
        self.assertEqual((self.libs[1]/"fake.py").read_text(),"VALUE=1\n")
        self.assertFalse((self.libs[1]/"bootstrap.py").exists())
        (self.libs[1]/"fake.py").write_text("VALUE=2\n")
        self.assertEqual((self.libs[0]/"fake.py").read_text(),"VALUE=1\n")
        self.assertTrue((self.new/".venv"/"bin"/"python").is_symlink())
    def test_changed_requirements(self):
        (self.new/"edge_tts"/"requirements.txt").write_text("fake==2\n")
        with self.assertRaisesRegex(mod.NotReusable,"Requirements changed"):
            mod.reuse(self.old,self.new)
        self.assertTrue((self.libs[1]/"bootstrap.py").exists())
    def test_changed_python(self):
        (self.old/".venv"/"pyvenv.cfg").write_text("version = 0.0.0\ninclude-system-site-packages = false\n")
        with self.assertRaisesRegex(mod.NotReusable,"Python version"):
            mod.reuse(self.old,self.new)
    def test_rejects_writable_package_or_symlink(self):
        path=self.libs[0]/"fake.py"
        path.chmod(0o666)
        with self.assertRaisesRegex(mod.NotReusable,"read-only to service"):
            mod.reuse(self.old,self.new)
        path.chmod(0o644)
        (self.libs[0]/"alias").symlink_to(path)
        with self.assertRaisesRegex(mod.NotReusable,"path type"):
            mod.reuse(self.old,self.new)
    def test_old_path_reference(self):
        (self.libs[0]/"old.pth").write_text(str(self.old)+"\n")
        with self.assertRaisesRegex(mod.NotReusable,"previous-release path"):
            mod.reuse(self.old,self.new)
