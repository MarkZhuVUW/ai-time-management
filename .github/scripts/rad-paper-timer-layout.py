"""Compile a disposable Paper-only layout probe; never modify product sources."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ANCHOR = '        if(restartSettingsStage==3) {'
SET_ANCHOR = '        if(restartSettingsStage==0) {'
FIELD_ANCHOR = '    static int restartSettingsStage = 0;'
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

SETTER = r"""
            if(Boolean.getBoolean("rad.paper.timer.test") && lastSubmitPaper && account.matches("(DU|DUR)[0-9]+") && sessionSettingsTitle(config,account)) {
                List<JTextField> timerFields = controls.stream().filter(c -> c instanceof JTextField x && !(x instanceof JPasswordField)
                    && x.isEditable() && x.isEnabled() && x.getText()!=null
                    && x.getText().matches("(?i)\\d{1,2}:\\d{2}(:\\d{2})?( ?[AP]M)?")).map(JTextField.class::cast).toList();
                if(timerFields.size()!=1)return "session_restart_blocked";
                JTextField timerField=timerFields.get(0);
                String prior=timerField.getText();
                // Match only the reviewed field's existing time format. No
                // change to live, API permissions, credentials or other controls.
                boolean meridiem=prior.toUpperCase(Locale.ROOT).endsWith("AM") || prior.toUpperCase(Locale.ROOT).endsWith("PM");
                String pattern=prior.indexOf(':')==1?(meridiem?"h":"H"):(meridiem?"hh":"HH");
                pattern+=":mm";
                if(prior.substring(prior.indexOf(':')+1).contains(":"))pattern+=":ss";
                if(meridiem)pattern+=prior.contains(" ")?" a":"a";
                var formatter=java.time.format.DateTimeFormatter.ofPattern(pattern,Locale.US);
                try {
                    java.time.LocalTime.parse(prior.toUpperCase(Locale.ROOT),formatter);
                    testPaperRestartTime=java.time.LocalTime.now().plusMinutes(10).withSecond(0).withNano(0);
                    testPaperRestartPattern=pattern;
                    timerField.setText(testPaperRestartTime.format(formatter));
                    if(timerField instanceof JFormattedTextField formatted)formatted.commitEdit();
                    timerField.postActionEvent();
                    if(!java.time.LocalTime.parse(timerField.getText().toUpperCase(Locale.ROOT),formatter).equals(testPaperRestartTime))
                        return "session_restart_blocked";
                } catch (java.time.DateTimeException | java.text.ParseException ignored) {
                    return "session_restart_blocked";
                }
            }
"""
VERIFY = r"""
            if(Boolean.getBoolean("rad.paper.timer.test") && lastSubmitPaper && account.matches("(DU|DUR)[0-9]+") && sessionSettingsTitle(config,account)) {
                List<JTextField> timerFields = controls.stream().filter(c -> c instanceof JTextField x && !(x instanceof JPasswordField)
                    && x.isEditable() && x.isEnabled() && x.getText()!=null
                    && x.getText().matches("(?i)\\d{1,2}:\\d{2}(:\\d{2})?( ?[AP]M)?")).map(JTextField.class::cast).toList();
                if(timerFields.size()!=1 || testPaperRestartTime==null || testPaperRestartPattern==null)
                    return "session_restart_blocked";
                try {
                    var formatter=java.time.format.DateTimeFormatter.ofPattern(testPaperRestartPattern,Locale.US);
                    if(!java.time.LocalTime.parse(timerFields.get(0).getText().toUpperCase(Locale.ROOT),formatter).equals(testPaperRestartTime))
                        return "session_restart_blocked";
                    boolean utc=java.time.ZoneId.systemDefault().getRules().isFixedOffset()
                        && java.time.ZoneId.systemDefault().getRules().getOffset(java.time.Instant.now()).equals(java.time.ZoneOffset.UTC);
                    Files.writeString(Path.of(System.getProperty("user.home"),".rad-paper-timer-verified"),
                        utc?"verified_utc":"verified_non_utc",StandardOpenOption.CREATE_NEW);
                } catch (java.time.DateTimeException | IOException ignored) { return "session_restart_blocked"; }
            }
"""
def instrument(source,timed=False):
    if source.count(ANCHOR)!=1:
        raise ValueError("Paper timer probe anchor did not match the reviewed source")
    result=source.replace(ANCHOR, INSERTION+ANCHOR, 1)
    if timed:
        if result.count(SET_ANCHOR)!=1 or result.count(FIELD_ANCHOR)!=1:
            raise ValueError("Paper timed-restart anchor did not match")
        result=result.replace(FIELD_ANCHOR,FIELD_ANCHOR+"\n    static java.time.LocalTime testPaperRestartTime;\n    static String testPaperRestartPattern;",1)
        result=result.replace(SET_ANCHOR,SET_ANCHOR+SETTER,1)
        result=result.replace(ANCHOR,ANCHOR+VERIFY,1)
    return result

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    parser.add_argument("revision")
    parser.add_argument("--timed",action="store_true")
    args=parser.parse_args()
    root=Path("deploy").resolve()
    with tempfile.TemporaryDirectory(prefix="rad-paper-layout-") as folder:
        work=Path(folder)
        shutil.copy2(root/"build_gateway_agent.py",work/"build_gateway_agent.py")
        shutil.copytree(root/"gateway-login",work/"gateway-login")
        source=work/"gateway-login/src/rad/gateway/LoginAgent.java"
        source.write_text(instrument(source.read_text(),timed=args.timed))
        subprocess.run([sys.executable,str(work/"build_gateway_agent.py"),str(args.output.resolve()),args.revision],
                       check=True,timeout=210)

if __name__=="__main__":main()
