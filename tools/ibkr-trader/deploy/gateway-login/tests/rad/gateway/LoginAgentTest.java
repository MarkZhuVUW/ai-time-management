package rad.gateway;

import java.awt.*;
import java.util.*;
import java.util.concurrent.atomic.AtomicInteger;
import javax.swing.*;
import javax.swing.event.DocumentEvent;
import javax.swing.event.DocumentListener;

/** Synthetic windows only; no account credentials, Gateway or broker connection. */
public final class LoginAgentTest {
    static JFrame frame;
    static JTextField user;
    static JPasswordField password;
    static JButton login;
    static AtomicInteger submitted;

    static void reset(String title) {
        for (Window window : Window.getWindows()) window.dispose();
        LoginAgent.lastId = ""; LoginAgent.lastSubmit = 0; LoginAgent.lastSubmitPaper = false;
        LoginAgent.paperWarningAcknowledged = false; LoginAgent.attempts.clear();
        frame = new JFrame(title); frame.setDefaultCloseOperation(JFrame.DISPOSE_ON_CLOSE);
        frame.setLayout(new FlowLayout());
        user = new JTextField(20); password = new JPasswordField(20);
        login = new JButton("Log In"); submitted = new AtomicInteger();
        login.addActionListener(event -> submitted.incrementAndGet());
        frame.add(new JLabel("Username")); frame.add(user);
        frame.add(new JLabel("Password")); frame.add(password); frame.add(login);
        frame.add(new JButton((String)null)); // icon-only controls may have null text
        frame.pack(); frame.setVisible(true);
    }

    static String id() { return UUID.randomUUID().toString(); }
    static void check(boolean condition, String name) { if (!condition) throw new AssertionError(name); }

    static final String PAPER_WARNING = "This is not a brokerage account.\n"
        + "This is a \"paper\" trading account in which you can engage in simulated trading.\n"
        + "Please confirm that you understand and wish to conduct simulated trading before proceeding.";
    static JDialog warning(String text, String label, AtomicInteger accepted, boolean editable) {
        JDialog dialog = new JDialog(frame, "Warning", false);
        dialog.setLayout(new FlowLayout());
        JTextArea message = new JTextArea(text); message.setEditable(editable);
        dialog.add(message);
        JButton button = new JButton(label);
        button.addActionListener(event -> accepted.incrementAndGet());
        dialog.add(button);
        dialog.pack(); dialog.setVisible(true);
        return dialog;
    }
    static void selectPaperFixture() {
        login.setText("Paper Log In");
        check(LoginAgent.login(id(), "synthetic-paper", "synthetic-pass", true).equals("awaiting_confirmation"),
            "synthetic paper mode submitted");
    }

    static void paperSettingsTest() throws Exception {
        final JCheckBox[] field = new JCheckBox[1];
        final AtomicInteger applied = new AtomicInteger(), closed = new AtomicInteger(), navigated = new AtomicInteger();
        LoginAgent.onUi(() -> {
            for (Window window:Window.getWindows()) window.dispose();
            LoginAgent.lastSubmitPaper=true;LoginAgent.paperSettingsApplied=false;LoginAgent.paperSettingsClosed=false;
            JFrame live=new JFrame("U123 Trader Workstation Configuration"); live.setLayout(new FlowLayout());
            JCheckBox liveField=new JCheckBox("Read-Only API",true);live.add(liveField);live.pack();live.setVisible(true);
            check(LoginAgent.paperApiStep().equals("paper_api_pending") && liveField.isSelected(),"live config is untouched");
            live.dispose();
            JDialog warning = new JDialog((Frame)null,"IBKR Gateway",false);
            warning.setLayout(new FlowLayout());
            warning.add(new JLabel("<html>An API client is attempting to send a request that needs API write access.<br>To allow this and similar subsequent actions, please uncheck the 'Read-Only API' checkbox<br>under API/Settings in Global Configuration.</html>"));
            JButton configure=new JButton("Configure API Settings");
            configure.addActionListener(event -> {
                navigated.incrementAndGet();warning.dispose();
                JFrame config=new JFrame("DU123 Trader Workstation Configuration (Simulated Trading)");
                config.setLayout(new FlowLayout());field[0]=new JCheckBox("Read-Only API",true);
                JButton apply=new JButton("Apply"),ok=new JButton("OK");
                apply.addActionListener(e -> applied.incrementAndGet());
                ok.addActionListener(e -> {closed.incrementAndGet();config.dispose();});
                config.add(field[0]);config.add(apply);config.add(ok);config.pack();config.setVisible(true);
            });
            warning.add(configure);warning.pack();warning.setVisible(true);
            LoginAgent.lastSubmitPaper=false;
            check(LoginAgent.paperApiStep().equals("paper_api_blocked") && navigated.get()==0,"live submission cannot navigate native warning");
            LoginAgent.lastSubmitPaper=true;
            check(LoginAgent.paperApiStep().equals("paper_api_pending"),"verified Paper warning queues native configuration");
            return true;
        });
        LoginAgent.onUi(() -> {
            check(navigated.get()==1 && field[0].isSelected(),"native warning opens exact Paper config");
            check(LoginAgent.paperApiStep().equals("paper_api_pending"),"verified checked Paper checkbox queues one click");
            return true;
        });
        LoginAgent.onUi(() -> {
            check(!field[0].isSelected(),"Paper checkbox unchecked");
            check(LoginAgent.paperApiStep().equals("paper_api_pending"),"apply queued");
            return true;
        });
        LoginAgent.onUi(() -> {
            check(applied.get()==1,"applied exactly once");
            check(LoginAgent.paperApiStep().equals("paper_api_pending"),"close queued");
            return true;
        });
        LoginAgent.onUi(() -> {
            check(closed.get()==1 && LoginAgent.paperApiStep().equals("paper_api_ready"),"native settings closed after apply");
            return true;
        });
    }

    static void paperSettingsMenuTest() throws Exception {
        final AtomicInteger navigated = new AtomicInteger();
        final JCheckBox[] field = new JCheckBox[1];
        LoginAgent.onUi(() -> {
            for (Window window : Window.getWindows()) window.dispose();
            LoginAgent.paperSettingsApplied=false;LoginAgent.paperSettingsClosed=false;
            JFrame gateway = new JFrame("IBKR Gateway");
            JMenuBar bar = new JMenuBar();
            JMenu configure = new JMenu("Configure");
            JMenuItem settings = new JMenuItem("Settings");
            settings.addActionListener(e -> {
                navigated.incrementAndGet();
                JFrame config = new JFrame("DU987 Trader Workstation Configuration (Simulated Trading)");
                config.setLayout(new FlowLayout());field[0]=new JCheckBox("Read-Only API",true);
                config.add(field[0]);config.add(new JButton("Apply"));config.add(new JButton("OK"));
                config.pack();config.setVisible(true);
            });
            configure.add(settings);
            bar.add(configure);gateway.setJMenuBar(bar);
            gateway.setSize(380,220);gateway.setVisible(true);
            LoginAgent.lastSubmitPaper=false;
            check(LoginAgent.paperApiStep().equals("paper_api_blocked") && navigated.get()==0,"live cannot open Configure menu");
            LoginAgent.lastSubmitPaper=true;
            check(LoginAgent.paperApiStep().equals("paper_api_pending"),"no warning opens Configure");
            return true;
        });
        for (int i=0;i<8 && navigated.get()==0;i++) {
            LoginAgent.onUi(() -> {check(LoginAgent.paperApiStep().equals("paper_api_pending"),"navigate native API menu");return true;});
            Thread.sleep(150);
        }
        LoginAgent.onUi(() -> {
            check(navigated.get()==1 && field[0]!=null && field[0].isSelected(),"Configure > Settings opens verified Paper configuration");
            check(LoginAgent.paperApiStep().equals("paper_api_pending"),"Paper settings from menu queue only verified checkbox");
            return true;
        });
        LoginAgent.onUi(() -> {check(!field[0].isSelected(),"menu path unchecked the Paper checkbox");return true;});
    }

    static void autoRestartTest(boolean paper) throws Exception {
        String account=paper?"DU123":"U123";
        AtomicInteger opens=new AtomicInteger(), applies=new AtomicInteger(), closes=new AtomicInteger();
        boolean[] persisted={false};
        LoginAgent.onUi(() -> {
            for(Window w:Window.getWindows())w.dispose();
            LoginAgent.lastSubmit=System.currentTimeMillis();LoginAgent.lastSubmitPaper=paper;
            LoginAgent.restartSettingsAccount="";LoginAgent.restartSettingsStage=0;LoginAgent.restartMenuOpened=false;
            JFrame gateway=new JFrame("IB Gateway");
            JMenuBar bar=new JMenuBar();JMenu configure=new JMenu("Configure");
            JMenuItem settings=new JMenuItem("Settings");
            settings.addActionListener(e -> {
                opens.incrementAndGet();
                JFrame config=new JFrame(account+" Trader Workstation Configuration"+(paper?" (Simulated Trading)":""));
                config.setLayout(new FlowLayout());
                javax.swing.tree.DefaultMutableTreeNode root=new javax.swing.tree.DefaultMutableTreeNode("Configuration");
                javax.swing.tree.DefaultMutableTreeNode security=new javax.swing.tree.DefaultMutableTreeNode("Lock and Exit");
                root.add(security);JTree tree=new JTree(root);
                JPanel options=new JPanel();
                JRadioButton restart=new JRadioButton("Auto restart",persisted[0]);
                JRadioButton logoff=new JRadioButton("Auto logoff",!persisted[0]);
                ButtonGroup group=new ButtonGroup();group.add(restart);group.add(logoff);
                JCheckBox unrelated=new JCheckBox("Read-Only API",true);
                options.add(restart);options.add(logoff);options.add(unrelated);options.setVisible(false);
                tree.addTreeSelectionListener(x -> {options.setVisible(tree.getLastSelectedPathComponent()==security);config.pack();});
                JButton apply=new JButton("Apply"),ok=new JButton("OK"),cancel=new JButton("Cancel");
                apply.addActionListener(x -> {check(unrelated.isSelected(),"API permission remains untouched");persisted[0]=restart.isSelected();applies.incrementAndGet();});
                ok.addActionListener(x -> {persisted[0]=restart.isSelected();config.dispose();});
                cancel.addActionListener(x -> {closes.incrementAndGet();config.dispose();});
                config.add(tree);config.add(options);config.add(apply);config.add(ok);config.add(cancel);config.pack();config.setVisible(true);
            });
            configure.add(settings);bar.add(configure);gateway.setJMenuBar(bar);gateway.setSize(380,220);gateway.setVisible(true);
            check(LoginAgent.sessionRestartStep(paper?"U123":"DU123").equals("session_restart_blocked"),"wrong mode never opens settings");
            return true;
        });
        String result="session_restart_pending";
        for(int i=0;i<35 && result.equals("session_restart_pending");i++) {
            result=LoginAgent.onUi(() -> LoginAgent.sessionRestartStep(account));
            Thread.sleep(80);
        }
        check(result.equals("session_restart_ready"),"native Auto restart re-read succeeds");
        check(persisted[0] && opens.get()==2 && applies.get()==1 && closes.get()==1,"only exact scheduling control changed and persisted");
        LoginAgent.onUi(() -> {for(Window w:Window.getWindows())w.dispose();return true;});
    }

    static void liveSettingsTest() throws Exception {
        final JCheckBox[] field=new JCheckBox[1];
        final AtomicInteger applied=new AtomicInteger(), closed=new AtomicInteger();
        LoginAgent.onUi(() -> {
            for (Window w:Window.getWindows()) w.dispose();
            LoginAgent.lastSubmit=System.currentTimeMillis();
            LoginAgent.lastSubmitPaper=false;
            LoginAgent.liveSettingsAccount="";
            LoginAgent.liveSettingsApplied=false;LoginAgent.liveSettingsClosed=false;
            JFrame paper=new JFrame("DU123 Trader Workstation Configuration (Simulated Trading)");
            JCheckBox paperField=new JCheckBox("Read-Only API",true);paper.add(paperField);paper.pack();paper.setVisible(true);
            check(LoginAgent.liveApiStep("U123").equals("live_api_blocked") && paperField.isSelected(),"Paper title blocks Live");
            paper.dispose();
            JFrame config=new JFrame("U123 Trader Workstation Configuration");
            config.setLayout(new FlowLayout());field[0]=new JCheckBox("Read-Only API",true);
            JButton apply=new JButton("Apply"),ok=new JButton("OK");
            apply.addActionListener(e -> applied.incrementAndGet());
            ok.addActionListener(e -> {closed.incrementAndGet();config.dispose();});
            config.add(field[0]);config.add(apply);config.add(ok);config.pack();config.setVisible(true);
            LoginAgent.lastSubmitPaper=true;
            check(LoginAgent.liveApiStep("U123").equals("live_api_blocked"),"Paper submission blocks Live");
            LoginAgent.lastSubmitPaper=false;
            check(LoginAgent.liveApiStep("DU123").equals("live_api_blocked"),"Paper account passed to Live blocks");
            check(LoginAgent.liveApiStep("U123").equals("live_api_pending"),"exact account checkbox queued");
            return true;
        });
        LoginAgent.onUi(() -> {
            check(!field[0].isSelected(),"Live checkbox unchecked");
            check(LoginAgent.liveApiStep("U999").equals("live_api_blocked"),"other account cannot apply");
            check(LoginAgent.liveApiStep("U123").equals("live_api_pending"),"Live apply queued");
            return true;
        });
        LoginAgent.onUi(() -> {
            check(applied.get()==1,"Live apply once");
            check(LoginAgent.liveApiStep("U123").equals("live_api_pending"),"Live close queued");
            return true;
        });
        LoginAgent.onUi(() -> {
            check(closed.get()==1 && LoginAgent.liveApiStep("U123").equals("live_api_ready"),"Live setting closed after apply");
            return true;
        });
    }

    public static void main(String[] ignored) throws Exception {
        try {
            EventQueue.invokeAndWait(() -> {
                reset("IB Gateway");
                check(LoginAgent.state().equals("login_ready"), "recognise official login structure");
                String request = id();
                String text = "Bookkeeper1122!$\\\"汉😀 ";
                check(LoginAgent.login(request, "synthetic-user", text, false).equals("awaiting_confirmation"), "attended submit");
                check(user.getText().equals("synthetic-user"), "username exact");
                check(Arrays.equals(password.getPassword(), text.toCharArray()), "password exact including repeated characters");
                check(submitted.get() == 1, "one explicit click");
                LoginAgent.login(request, "replacement", "replacement", false);
                check(submitted.get() == 1 && user.getText().equals("synthetic-user"), "nonce prevents repeat and replacement");
                check(LoginAgent.login(id(), "user", "pass", false).equals("rate_limited"), "rapid repeat denied");

                reset("IB Gateway"); login.setEnabled(false);
                DocumentListener validation = new DocumentListener() {
                    void update() { login.setEnabled(!user.getText().isEmpty() && password.getPassword().length > 0); }
                    public void insertUpdate(DocumentEvent event) { update(); }
                    public void removeUpdate(DocumentEvent event) { update(); }
                    public void changedUpdate(DocumentEvent event) { update(); }
                };
                user.getDocument().addDocumentListener(validation); password.getDocument().addDocumentListener(validation);
                check(LoginAgent.state().equals("login_ready"), "empty form recognisable with disabled login button");
                check(LoginAgent.login(id(), "user", "pass", false).equals("awaiting_confirmation") && submitted.get()==1, "document validation enables one login");
                reset("IB Gateway"); login.setEnabled(false);
                check(LoginAgent.login(id(), "user", "pass", false).equals("unsupported_layout") && submitted.get()==0, "persistently disabled button never claims success");
                check(user.getText().isEmpty() && password.getPassword().length==0, "incomplete submit clears fields");

                reset("Unrelated finance window");
                check(!LoginAgent.state().equals("login_ready"), "unrelated title ignored");
                LoginAgent.login(id(), "must-not-type", "must-not-type", false);
                check(user.getText().isEmpty() && submitted.get() == 0, "wrong window untouched");

                reset("IBKR Gateway");
                frame.add(new JTextField(5)); frame.pack();
                check(LoginAgent.login(id(), "must-not-type", "must-not-type", false).equals("unsupported_layout"), "ambiguous field rejected");
                check(user.getText().isEmpty() && password.getPassword().length == 0, "ambiguous form untouched");

                reset("IB Gateway");
                user.setEnabled(false); password.setEnabled(false);
                check(LoginAgent.state().equals("awaiting_confirmation"), "busy form is not ready");
                check(LoginAgent.login(id(), "must-not-type", "must-not-type", false).equals("unsupported_layout"), "disabled form not overwritten");

                reset("IB Gateway");
                JDialog failure = new JDialog(frame, "Login failed", false);
                JButton ok = new JButton("OK"); failure.add(ok); failure.pack(); failure.setVisible(true);
                ok.addActionListener(event -> failure.dispose());
                check(LoginAgent.state().equals("login_rejected"), "mapped error without echoing UI text");
                check(LoginAgent.login(id(), "retry-user", "retry-pass", false).equals("awaiting_confirmation"), "explicit retry dismisses only recognised error");
                check(submitted.get() == 1 && !failure.isShowing(), "retry once");

                reset("Interactive Brokers Gateway");
                for (int i = 0; i < 3; i++) {
                    LoginAgent.lastSubmit = 0;
                    check(LoginAgent.login(id(), "user", "pass", false).equals("awaiting_confirmation"), "bounded explicit attempts");
                }
                LoginAgent.lastSubmit = 0;
                check(LoginAgent.login(id(), "user", "pass", false).equals("rate_limited") && submitted.get() == 3, "fourth attempt denied");
                check(!LoginAgent.valid("line\nbreak") && !LoginAgent.valid("") && LoginAgent.valid(" a$ "), "credential shape preserves spaces");
                // Paper mode: the Paper Trading toggle must be selected and
                // the relabelled submit used; live credentials are not sent
                // into a paper form and vice versa.
                reset("IB Gateway");
                JToggleButton liveToggle = new JToggleButton("Live Trading", true);
                JToggleButton paperToggle = new JToggleButton("Paper Trading", false);
                ButtonGroup modes = new ButtonGroup(); modes.add(liveToggle); modes.add(paperToggle);
                paperToggle.addActionListener(event -> login.setText("Paper Log In"));
                liveToggle.addActionListener(event -> login.setText("Log In"));
                frame.add(liveToggle); frame.add(paperToggle); frame.pack();
                check(LoginAgent.login(id(), "paper-user", "paper-pass", true).equals("awaiting_confirmation"),
                    "paper login submitted");
                check(paperToggle.isSelected() && !liveToggle.isSelected(), "paper toggle selected");
                check(login.getText().equals("Paper Log In") && submitted.get() == 1, "paper submit clicked once");
                check(user.getText().equals("paper-user"), "paper username exact");

                // Actual native Paper warning text from production, synthetic credentials only.
                reset("IB Gateway");
                selectPaperFixture();
                AtomicInteger accepted = new AtomicInteger();
                JDialog disclaimer = warning(PAPER_WARNING, "I understand and accept", accepted, false);
                check(LoginAgent.state().equals("awaiting_confirmation") && accepted.get()==1,
                    "explicit paper submit acknowledges exact simulator disclaimer");
                LoginAgent.state();
                check(accepted.get()==1, "same warning is never acknowledged twice");
                disclaimer.dispose();

                reset("IB Gateway");
                accepted.set(0);
                check(LoginAgent.login(id(), "synthetic-live", "synthetic-pass", false).equals("awaiting_confirmation"),
                    "synthetic live submit");
                disclaimer = warning(PAPER_WARNING, "I understand and accept", accepted, false);
                LoginAgent.state();
                check(accepted.get()==0, "never acknowledge paper warning for a live attempt");
                disclaimer.dispose();

                reset("IB Gateway");
                selectPaperFixture();
                disclaimer = warning("Confirm your second factor authentication", "I understand and accept", accepted, false);
                LoginAgent.state();
                check(accepted.get()==0, "unrelated security or warning dialog remains untouched");
                disclaimer.dispose();

                reset("IB Gateway"); selectPaperFixture();
                disclaimer = warning(PAPER_WARNING, "I understand and accept", accepted, true);
                LoginAgent.state();
                check(accepted.get()==0, "never infer warning from editable fields");
                disclaimer.dispose();

                reset("IB Gateway"); selectPaperFixture();
                LoginAgent.lastSubmit -= 180001;
                disclaimer = warning(PAPER_WARNING, "I understand and accept", accepted, false);
                LoginAgent.state();
                check(accepted.get()==0, "stale attempt cannot acknowledge warning");
                disclaimer.dispose();

                reset("IB Gateway"); selectPaperFixture();
                JDialog other = warning(PAPER_WARNING, "I understand and accept", accepted, false);
                disclaimer = warning(PAPER_WARNING, "I understand and accept", accepted, false);
                LoginAgent.state();
                check(accepted.get()==0, "ambiguous warning dialogs are left untouched");
                disclaimer.dispose(); other.dispose();
                check(LoginAgent.paperDisclaimerText("<html>"+PAPER_WARNING.replace("\"","&quot;").replace("\n","<br>")+"</html>"),
                    "normalise official HTML label text");
                check(!LoginAgent.paperDisclaimerText("This is not a brokerage account. Please confirm."),
                    "partial text cannot be accepted");

                reset("IB Gateway");
                check(LoginAgent.login(id(), "paper-user", "paper-pass", true).equals("unsupported_layout")
                    && submitted.get() == 0 && user.getText().isEmpty(),
                    "paper login without mode controls fails closed");

                // Some native builds use ordinary buttons for the account
                // selector. An explicit Paper label or selected toggle is
                // required after the click; a generic login must not be
                // sent to an unproven mode.
                reset("IB Gateway");
                JButton paperButton = new JButton("Paper Trading");
                JButton liveButton = new JButton("Live Trading");
                paperButton.addActionListener(event -> login.setText("Paper Log In"));
                frame.add(paperButton); frame.add(liveButton); frame.pack();
                check(LoginAgent.login(id(), "paper-user", "paper-pass", true).equals("awaiting_confirmation")
                    && submitted.get()==1 && login.getText().equals("Paper Log In"),
                    "ordinary paper selector establishes mode before submit");

                reset("IB Gateway");
                frame.add(new JButton("Paper Trading")); frame.add(new JButton("Live Trading")); frame.pack();
                check(LoginAgent.login(id(), "must-not-type", "must-not-type", true).equals("unsupported_layout")
                    && submitted.get()==0 && user.getText().isEmpty(),
                    "ordinary paper selector without proof does not submit");

                reset("IB Gateway");
                check(LoginAgent.login(id(), "paper-user", "paper-pass", false).equals("awaiting_confirmation"),
                    "submit before native inline failure");
                JLabel inlineFailure = new JLabel("Login failed: Passwords are case sensitive.");
                frame.add(inlineFailure); frame.pack();
                check(LoginAgent.state().equals("login_rejected"), "inline rejection is recognised without exposing text");
                for (Window window : Window.getWindows()) window.dispose();
            });
            paperSettingsTest();
            paperSettingsMenuTest();
            liveSettingsTest();
            autoRestartTest(true);
            autoRestartTest(false);
            check(LoginAgent.onUi(() -> EventQueue.isDispatchThread()), "mutations execute on Swing thread");
            System.out.println("Synthetic Swing: exact field transfer, one click, nonce, rate limit, wrong/ambiguous/disabled forms, explicit retry PASS");
            System.exit(0);
        } catch (Throwable error) {
            // Synthetic diagnostic contains assertions only, never real input.
            error.printStackTrace(); System.exit(1);
        }
    }
}
