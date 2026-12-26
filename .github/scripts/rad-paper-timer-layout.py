"""Compile a disposable Paper-only layout probe; never modify product sources."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ANCHOR = '        if(restartSettingsStage==3) {'
INSERTION = r'''        if(lastSubmitPaper && account.matches("(DU|DUR)[0-9]+") && sessionSettingsTitle(config,account)) {
            // The exact Paper configuration window has been verified by the
            // existing bridge. Count only time-shaped widget types, no text,
            // account numbers, control values, titles, or screenshots.
            long dateSpinners=controls.stream().filter(c -> c instanceof JSpinner x && x.getModel() instanceof SpinnerDateModel).count();
            long numberSpinners=controls.stream().filter(c -> c instanceof JSpinner x && x.getModel() instanceof SpinnerNumberModel).count();
            long timeFields=controls.stream().filter(c -> c instanceof JTextField x && !(x instanceof JPasswordField)
                && x.isEditable() && x.isEnabled() && x.getText()!=null
                && x.getText().matches("(?i)\\d{1,2}:\\d{2}(:\\d{2})?( ?[AP]M)?")).count();
            long meridiem=controls.stream().filter(c -> c instanceof JComboBox<?> x && x.getItemCount()==2
                && (("AM".equals(x.getItemAt(0)) && "PM".equals(x.getItemAt(1)))
                    || ("PM".equals(x.getItemAt(0)) && "AM".equals(x.getItemAt(1))))).count();
            if(dateSpinners<=64 && numberSpinners<=64 && timeFields<=64 && meridiem<=64) {
                try {
                    Files.writeString(Path.of(System.getProperty("user.home"),".rad-paper-timer-layout"),
                        dateSpinners+","+numberSpinners+","+timeFields+","+meridiem, StandardOpenOption.CREATE_NEW);
                } catch (IOException ignored) { /* Probe is diagnostic only. */ }
            }
        }
'''

def instrument(source):
    if source.count(ANCHOR)!=1:
        raise ValueError("Paper timer probe anchor did not match the reviewed source")
    return source.replace(ANCHOR, INSERTION+ANCHOR, 1)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    parser.add_argument("revision")
    args=parser.parse_args()
    root=Path("deploy").resolve()
    with tempfile.TemporaryDirectory(prefix="rad-paper-layout-") as folder:
        work=Path(folder)
        shutil.copy2(root/"build_gateway_agent.py",work/"build_gateway_agent.py")
        shutil.copytree(root/"gateway-login",work/"gateway-login")
        source=work/"gateway-login/src/rad/gateway/LoginAgent.java"
        source.write_text(instrument(source.read_text()))
        subprocess.run([sys.executable,str(work/"build_gateway_agent.py"),str(args.output.resolve()),args.revision],
                       check=True,timeout=210)

if __name__=="__main__":main()
