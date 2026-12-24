package rad.gateway;

import java.awt.*;
import java.io.*;
import java.lang.instrument.Instrumentation;
import java.net.*;
import java.nio.*;
import java.nio.channels.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.*;
import java.util.List;
import java.util.concurrent.*;
import javax.swing.*;

/** Attended login only: a private local command fills the visible IBKR form.
 * No IBKR internals, stored credentials, trading functions or keyboard events.
 */
public final class LoginAgent {
    static String lastId = "";
    static long lastSubmit = 0;
    static boolean lastSubmitPaper = false;
    static boolean paperWarningAcknowledged = false;
    static boolean paperSettingsApplied = false;
    static boolean paperSettingsClosed = false;
    static String liveSettingsAccount = "";
    static boolean liveSettingsApplied = false;
    static boolean liveSettingsClosed = false;
    static String restartSettingsAccount = "";
    static int restartSettingsStage = 0;
    static boolean restartMenuOpened = false;
    static final ArrayDeque<Long> attempts = new ArrayDeque<>();
    static final Set<String> loginLabels = Set.of("Login", "Log In");
    // Paper forms label the submit "Paper Log In" on current Gateway builds;
    // older builds keep "Log In" after the Paper Trading toggle is selected
    // (the toggle state is verified above before any credential is filled).
    static final Set<String> paperLoginLabels = Set.of("Paper Log In", "Login", "Log In");

    public static void premain(String path, Instrumentation unused) {
        if (!"/run/rad-gateway-login/control.sock".equals(path)) return;
        Thread worker = new Thread(() -> serve(Path.of(path)), "rad-attended-login");
        worker.setDaemon(true);
        worker.start();
    }

    static void serve(Path path) {
        try (ServerSocketChannel server = ServerSocketChannel.open(StandardProtocolFamily.UNIX)) {
            Files.deleteIfExists(path);
            server.bind(UnixDomainSocketAddress.of(path));
            Files.setPosixFilePermissions(path, PosixFilePermissions.fromString("rw-rw----"));
            // Requests are bounded and serial; no credentials enter a work queue.
            while (true) try (SocketChannel client = server.accept()) { exchange(client); }
            catch (Exception ignored) { /* Never log requests, UI text or exception values. */ }
        } catch (Exception ignored) { /* Optional bridge fails closed; official GUI still runs. */ }
    }

    static void read(SocketChannel channel, ByteBuffer buffer, long deadline) throws IOException {
        try (Selector selector = Selector.open()) {
            channel.register(selector, SelectionKey.OP_READ);
            while (buffer.hasRemaining()) {
                int count = channel.read(buffer);
                if (count < 0) throw new EOFException();
                if (System.nanoTime() > deadline) throw new IOException("Read timeout");
                if (count == 0) selector.select(50);
                selector.selectedKeys().clear();
            }
        }
        buffer.flip();
    }

    static String field(SocketChannel channel, long deadline) throws IOException {
        ByteBuffer size = ByteBuffer.allocate(4); read(channel, size, deadline);
        int count = size.getInt();
        if (count < 0 || count > 2048) throw new IOException("Invalid field size");
        ByteBuffer value = ByteBuffer.allocate(count); read(channel, value, deadline);
        return StandardCharsets.UTF_8.newDecoder().decode(value).toString();
    }

    static void exchange(SocketChannel channel) throws Exception {
        channel.configureBlocking(false);
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(4);
        String command = field(channel, deadline);
        String result;
        if (command.equals("STATUS")) result = onUi(() -> state());
        else if (command.equals("PAPER_API_SETTINGS")) result = onUi(LoginAgent::paperApiStep);
        else if (command.equals("SESSION_RESTART") || command.equals("SESSION_RESTART_CANCEL")) {
            String account = field(channel, deadline);
            result = onUi(() -> command.equals("SESSION_RESTART")
                ? sessionRestartStep(account) : cancelSessionRestart(account));
        }
        else if (command.equals("LIVE_API_SETTINGS")) {
            String account = field(channel, deadline);
            result = onUi(() -> liveApiStep(account));
        }
        else if (command.equals("LOGIN") || command.equals("LOGIN_PAPER")) {
            String id = field(channel, deadline), user = field(channel, deadline), password = field(channel, deadline);
            boolean paper = command.equals("LOGIN_PAPER");
            if (!id.matches("[0-9a-f-]{36}") || !valid(user) || !valid(password)) result = "invalid_request";
            else result = onUi(() -> login(id, user, password, paper));
        } else result = "invalid_request";
        byte[] bytes = result.getBytes(StandardCharsets.UTF_8);
        ByteBuffer response = ByteBuffer.allocate(4 + bytes.length).putInt(bytes.length).put(bytes); response.flip();
        long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
        while (response.hasRemaining()) {
            channel.write(response);
            if (System.nanoTime() > end) throw new IOException("Write timeout");
            if (response.hasRemaining()) Thread.sleep(5);
        }
    }

    static boolean valid(String value) {
        return !value.isEmpty() && value.length() <= 256 && value.chars().noneMatch(c -> c < 32 || c == 127);
    }

    static <T> T onUi(Callable<T> callback) throws Exception {
        FutureTask<T> task = new FutureTask<>(callback);
        EventQueue.invokeLater(task);
        try { return task.get(3, TimeUnit.SECONDS); }
        catch (Exception error) { task.cancel(false); throw error; }
    }

    static List<Component> visibleComponents(Container parent) {
        List<Component> result = new ArrayList<>();
        for (Component child : parent.getComponents()) if (child.isShowing()) {
            result.add(child);
            if (child instanceof Container nested) result.addAll(visibleComponents(nested));
        }
        return result;
    }

    static boolean gateway(Window window) {
        if (!(window instanceof Frame frame) || !window.isShowing()) return false;
        String title = frame.getTitle().toLowerCase(Locale.ROOT);
        return title.contains("ib gateway") || title.contains("ibkr gateway") || title.contains("interactive brokers gateway");
    }

    static AbstractButton button(List<Component> components, Set<String> labels) {
        List<AbstractButton> matches = components.stream().filter(c -> c instanceof AbstractButton)
            .map(c -> (AbstractButton)c).filter(b -> b.getText() != null && labels.contains(b.getText())).toList();
        return matches.size() == 1 ? matches.get(0) : null;
    }

    static Window loginWindow() {
        List<Window> matches = Arrays.stream(Window.getWindows()).filter(LoginAgent::gateway)
            .filter(w -> button(visibleComponents(w), Set.of("Login", "Log In", "Paper Log In")) != null).toList();
        return matches.size() == 1 ? matches.get(0) : null;
    }

    static JDialog rejection() {
        for (Window window : Window.getWindows()) if (window instanceof JDialog dialog && dialog.isShowing()) {
            Window owner = dialog.getOwner();
            while (owner != null && !(owner instanceof Frame)) owner = owner.getOwner();
            if (owner == null || !gateway(owner)) continue;
            String text = dialog.getTitle();
            for (Component c : visibleComponents(dialog)) if (c instanceof JLabel label) text += " " + label.getText();
            if (rejectedText(text)) return dialog;
        }
        return null;
    }

    static boolean rejectedText(String raw) {
        if (raw == null) return false;
        String text = raw.toLowerCase(Locale.ROOT);
        return text.contains("unrecognized username") || text.contains("invalid username")
                || text.contains("login failed") || text.contains("authentication failed")
                || text.contains("incorrect password") || text.contains("invalid password")
                || text.contains("incorrect username or password") || text.contains("invalid login");
    }

    static boolean inlineRejected(List<Component> components) {
        // Static instructions may contain password guidance. Only classify
        // explicit rejection wording after an attended submission; never
        // capture a field, username, credential or arbitrary UI text.
        return lastSubmit > 0 && components.stream().anyMatch(c ->
            c instanceof JLabel label && rejectedText(label.getText()));
    }

    /**
     * IBKR displays this one informational disclaimer after a Paper login.
     * Paper mode was explicitly selected by the owner; never acknowledge
     * other warnings, live mode, MFA requests or an old/ambiguous dialog.
     */
    static boolean paperDisclaimerText(String raw) {
        if (raw == null) return false;
        String text = raw.replaceAll("<[^>]*>", " ").replace("&quot;", "\"")
            .replace("&nbsp;", " ").replace('\u201c', '"').replace('\u201d', '"')
            .replaceAll("\\s+", " ").strip().toLowerCase(Locale.ROOT);
        return text.contains("this is not a brokerage account")
            && text.contains("this is a \"paper\" trading account")
            && text.contains("you can engage in simulated trading")
            && text.contains("please confirm that you understand and wish to conduct simulated trading before proceeding");
    }

    static String warningTitle(Window window) {
        if (window instanceof Dialog dialog) return dialog.getTitle();
        if (window instanceof Frame frame) return frame.getTitle();
        return "";
    }

    static AbstractButton paperWarningButton(Window window) {
        if (!window.isShowing() || !"Warning".equals(warningTitle(window))) return null;
        List<Component> components = visibleComponents(window);
        StringBuilder text = new StringBuilder();
        for (Component component : components) {
            if (component instanceof JLabel label && label.getText() != null)
                text.append(' ').append(label.getText());
            else if (component instanceof Label label && label.getText() != null)
                text.append(' ').append(label.getText());
            else if (component instanceof javax.swing.text.JTextComponent area
                    && !(area instanceof JTextField) && !area.isEditable())
                text.append(' ').append(area.getText());
        }
        if (!paperDisclaimerText(text.toString())) return null;
        AbstractButton accept = button(components, Set.of("I understand and accept"));
        return accept != null && accept.isEnabled() ? accept : null;
    }

    static boolean acknowledgePaperWarning() {
        long elapsed = System.currentTimeMillis() - lastSubmit;
        if (!lastSubmitPaper || paperWarningAcknowledged || lastSubmit == 0 || elapsed < 0 || elapsed >= 180000)
            return false;
        List<AbstractButton> matches = Arrays.stream(Window.getWindows())
            .map(LoginAgent::paperWarningButton).filter(Objects::nonNull).toList();
        if (matches.size() != 1) return false;
        // Mark before action: polling and a lost response never repeat the click.
        paperWarningAcknowledged = true;
        matches.get(0).doClick(0);
        return true;
    }


    // Called only after the private application verifies this is an
    // opted-in Paper SDK session and the owner explicitly requests resume.
    // Navigation and clicks use visible native controls, never IBKR internals.
    static boolean paperSettingsTitle(Window window) {
        return warningTitle(window).matches("(DU|DUR)[0-9]+ Trader Workstation Configuration \\(Simulated Trading\\)");
    }

    static boolean readOnlyWarning(Window window) {
        if (!window.isShowing() || !Set.of("IBKR Gateway", "IB Gateway").contains(warningTitle(window))) return false;
        StringBuilder text = new StringBuilder();
        for (Component c : visibleComponents(window)) {
            if (c instanceof JLabel label && label.getText() != null) text.append(' ').append(label.getText());
            else if (c instanceof javax.swing.text.JTextComponent area &&
                     !(area instanceof JTextField) && !area.isEditable()) text.append(' ').append(area.getText());
        }
        String normalized = text.toString().replaceAll("<[^>]*>", " ").replaceAll("\\s+", " ")
            .toLowerCase(Locale.ROOT);
        return normalized.contains("an api client is attempting to send a request that needs api write access")
            && normalized.contains("read-only api") && normalized.contains("api/settings in global configuration");
    }

    static String queuePaperClick(AbstractButton b) {
        if (b == null || !b.isEnabled() || !b.isShowing()) return "paper_api_blocked";
        // A modal dialog may start a nested Swing event loop. Return before
        // dispatching the click; the next request inspects the resulting UI.
        EventQueue.invokeLater(() -> { if (b.isShowing() && b.isEnabled()) b.doClick(0); });
        return "paper_api_pending";
    }

    static boolean selectApiSettings(Window config) {
        List<JTree> trees = visibleComponents(config).stream().filter(JTree.class::isInstance)
            .map(JTree.class::cast).toList();
        if (trees.size()!=1) return false;
        JTree tree = trees.get(0);
        javax.swing.tree.TreeModel model = tree.getModel();
        Object root = model.getRoot();
        if (root == null || !"Configuration".equals(root.toString())) return false;
        List<javax.swing.tree.TreePath> paths = new ArrayList<>();
        for (int i=0; i<model.getChildCount(root); i++) {
            Object api=model.getChild(root,i);
            if (!"API".equals(api.toString())) continue;
            for (int j=0; j<model.getChildCount(api); j++) {
                Object settings=model.getChild(api,j);
                if ("Settings".equals(settings.toString()))
                    paths.add(new javax.swing.tree.TreePath(new Object[]{root,api,settings}));
            }
        }
        if (paths.size()!=1) return false;
        tree.expandPath(paths.get(0).getParentPath());
        tree.setSelectionPath(paths.get(0)); tree.scrollPathToVisible(paths.get(0));
        return true;
    }

    // Gateway may reject an API request without showing its warning dialog.
    // In that case the same official settings are reachable through the
    // visible Configure > Settings menu. Only operate exact controls
    // from one verified Gateway frame, after an attended Paper submission.
    static JMenuItem menuEntry(JPopupMenu popup, Set<String> labels) {
        List<JMenuItem> matches = Arrays.stream(popup.getComponents())
            .filter(JMenuItem.class::isInstance).map(JMenuItem.class::cast)
            .filter(item -> item.isEnabled() && item.getText()!=null && labels.contains(item.getText())).toList();
        return matches.size() == 1 ? matches.get(0) : null;
    }

    static String openPaperSettingsMenu() {
        List<Window> gateways = Arrays.stream(Window.getWindows())
            .filter(LoginAgent::gateway).toList();
        if (gateways.size() != 1) return "paper_api_pending";
        Window main = gateways.get(0);
        AbstractButton configure = button(visibleComponents(main), Set.of("Configure"));
        if (configure == null || !configure.isEnabled()) return "paper_api_pending";
        // Swing popup menus are not ordinary children of the main window.
        // Find only a popup anchored to this exact Configure control.
        JPopupMenu root = configure instanceof JMenu menu ? menu.getPopupMenu() : null;
        if (root == null) {
            for (MenuElement element : MenuSelectionManager.defaultManager().getSelectedPath()) {
                if (element instanceof JPopupMenu popup && popup.getInvoker() == configure) root = popup;
            }
        }
        if (root == null || !root.isShowing()) {
            if (configure instanceof JMenu menu) {
                EventQueue.invokeLater(() -> { if (menu.isShowing() && menu.isEnabled()) menu.setPopupMenuVisible(true); });
                return "paper_api_pending";
            }
            return queuePaperClick(configure);
        }
        JMenuItem settings = menuEntry(root, Set.of("Settings"));
        return settings instanceof JMenu ? "paper_api_blocked" : queuePaperClick(settings);
    }

    static String paperApiStep() {
        if (!lastSubmitPaper || loginWindow() != null) return "paper_api_blocked";
        List<Window> configs = Arrays.stream(Window.getWindows()).filter(Window::isShowing)
            .filter(LoginAgent::paperSettingsTitle).toList();
        if (configs.size()>1) return "paper_api_blocked";
        Window config = configs.isEmpty() ? null : configs.get(0);
        AbstractButton setting = config == null ? null : button(visibleComponents(config), Set.of("Read-Only API"));
        List<Window> warnings = Arrays.stream(Window.getWindows()).filter(LoginAgent::readOnlyWarning).toList();
        if (warnings.size()>1) return "paper_api_blocked";
        if (warnings.size()==1) {
            paperSettingsClosed=false;
            // Existing settings page: dismiss only this verified broker warning.
            return queuePaperClick(button(visibleComponents(warnings.get(0)),
                Set.of(setting instanceof JCheckBox ? "Close" : "Configure API Settings")));
        }
        if (config == null) {
            if (paperSettingsApplied && paperSettingsClosed) {
                paperSettingsApplied=false;paperSettingsClosed=false;
                return "paper_api_ready";
            }
            return openPaperSettingsMenu();
        }
        if (!(setting instanceof JCheckBox checkbox)) {
            return selectApiSettings(config) ? "paper_api_pending" : "paper_api_blocked";
        }
        if (checkbox.isSelected()) {
            paperSettingsApplied=false;paperSettingsClosed=false;
            if (!checkbox.isEnabled()) return "paper_api_blocked";
            EventQueue.invokeLater(() -> {
                if (checkbox.isShowing() && checkbox.isEnabled() && checkbox.isSelected()
                    && paperSettingsTitle(SwingUtilities.getWindowAncestor(checkbox))) checkbox.doClick(0);
            });
            return "paper_api_pending";
        }
        // Never touch another setting. Apply the unchecked native option,
        // then close; the SDK must independently verify the order window.
        if (!paperSettingsApplied) {
            AbstractButton apply=button(visibleComponents(config),Set.of("Apply"));
            if (apply==null) return "paper_api_blocked";
            paperSettingsApplied=true;
            if (apply.isEnabled()) return queuePaperClick(apply);
        }
        AbstractButton ok=button(visibleComponents(config),Set.of("OK"));
        if (ok==null || !ok.isEnabled()) return "paper_api_blocked";
        paperSettingsClosed=true;
        return queuePaperClick(ok);
    }

    // Explicitly separated from Paper. A verified SDK account is supplied
    // over the private socket; the native configuration title must match it
    // exactly, including absence of the simulated-trading suffix.
    static boolean liveSettingsTitle(Window window, String account) {
        return account.matches("U[0-9]+") && window != null &&
            warningTitle(window).equals(account + " Trader Workstation Configuration");
    }

    static boolean liveModeReady(String account) {
        return account.matches("U[0-9]+") && lastSubmit > 0 && !lastSubmitPaper
            && loginWindow() == null;
    }

    static String queueLiveClick(AbstractButton b, Window owner, String account) {
        if (b == null || !b.isEnabled() || !b.isShowing()) return "live_api_blocked";
        long submission = lastSubmit;
        EventQueue.invokeLater(() -> {
            if (lastSubmit == submission && liveModeReady(account) && owner.isShowing()
                && b.isShowing() && b.isEnabled()
                && (!(b instanceof JCheckBox checkbox) || checkbox.isSelected())
                && (liveSettingsTitle(owner, account) || gateway(owner) || readOnlyWarning(owner)))
                b.doClick(0);
        });
        return "live_api_pending";
    }

    static String openLiveSettingsMenu(String account) {
        List<Window> gateways = Arrays.stream(Window.getWindows()).filter(LoginAgent::gateway).toList();
        if (gateways.size() != 1) return "live_api_pending";
        Window main = gateways.get(0);
        AbstractButton configure = button(visibleComponents(main), Set.of("Configure"));
        if (configure == null || !configure.isEnabled()) return "live_api_pending";
        JPopupMenu root = configure instanceof JMenu menu ? menu.getPopupMenu() : null;
        if (root == null) {
            for (MenuElement element : MenuSelectionManager.defaultManager().getSelectedPath())
                if (element instanceof JPopupMenu popup && popup.getInvoker()==configure) root=popup;
        }
        if (root == null || !root.isShowing()) {
            if (configure instanceof JMenu menu) {
                long submission=lastSubmit;
                EventQueue.invokeLater(() -> {
                    if (submission==lastSubmit && liveModeReady(account) && main.isShowing()
                        && menu.isShowing() && menu.isEnabled()) menu.setPopupMenuVisible(true);
                });
                return "live_api_pending";
            }
            return queueLiveClick(configure, main, account);
        }
        JMenuItem settings=menuEntry(root, Set.of("Settings"));
        return settings instanceof JMenu ? "live_api_blocked" : queueLiveClick(settings, main, account);
    }

    static String liveApiStep(String account) {
        if (!liveModeReady(account)) return "live_api_blocked";
        if (!liveSettingsAccount.isEmpty() && !liveSettingsAccount.equals(account)) return "live_api_blocked";
        liveSettingsAccount=account;
        List<Window> configs = Arrays.stream(Window.getWindows()).filter(Window::isShowing)
            .filter(w -> warningTitle(w).contains("Trader Workstation Configuration")).toList();
        if (configs.size()>1 || (!configs.isEmpty() && !liveSettingsTitle(configs.get(0), account)))
            return "live_api_blocked";
        Window config=configs.isEmpty()?null:configs.get(0);
        AbstractButton setting=config==null?null:button(visibleComponents(config),Set.of("Read-Only API"));
        List<Window> warnings=Arrays.stream(Window.getWindows()).filter(LoginAgent::readOnlyWarning).toList();
        if (warnings.size()>1) return "live_api_blocked";
        if (warnings.size()==1) {
            liveSettingsClosed=false;
            return queueLiveClick(button(visibleComponents(warnings.get(0)),
                Set.of(setting instanceof JCheckBox ? "Close" : "Configure API Settings")),warnings.get(0), account);
        }
        if (config==null) {
            if (liveSettingsApplied && liveSettingsClosed) {
                liveSettingsApplied=false;liveSettingsClosed=false;liveSettingsAccount="";
                return "live_api_ready";
            }
            return openLiveSettingsMenu(account);
        }
        if (!(setting instanceof JCheckBox checkbox))
            return selectApiSettings(config) ? "live_api_pending" : "live_api_blocked";
        if (checkbox.isSelected()) {
            liveSettingsApplied=false;liveSettingsClosed=false;
            return queueLiveClick(checkbox,config,account);
        }
        if (!liveSettingsApplied) {
            AbstractButton apply=button(visibleComponents(config),Set.of("Apply"));
            if (apply==null) return "live_api_blocked";
            liveSettingsApplied=true;
            if (apply.isEnabled()) return queueLiveClick(apply,config,account);
        }
        AbstractButton ok=button(visibleComponents(config),Set.of("OK"));
        if (ok==null || !ok.isEnabled()) return "live_api_blocked";
        liveSettingsClosed=true;
        return queueLiveClick(ok,config,account);
    }

    // This is a session-lifetime setting only. Never change API permissions,
    // lock/password options, time of day, credentials or order settings.
    static boolean sessionModeReady(String account) {
        return account != null && lastSubmit > 0 && loginWindow() == null
            && (lastSubmitPaper ? account.matches("(DU|DUR)[0-9]+") : account.matches("U[0-9]+"));
    }
    static boolean sessionSettingsTitle(Window window, String account) {
        return sessionModeReady(account) && warningTitle(window).equals(account + " Trader Workstation Configuration"
            + (lastSubmitPaper ? " (Simulated Trading)" : ""));
    }
    static List<Window> sessionConfigs() {
        return Arrays.stream(Window.getWindows()).filter(Window::isShowing)
            .filter(w -> warningTitle(w).contains("Trader Workstation Configuration")).toList();
    }
    static boolean selectLockAndExit(Window config) {
        List<JTree> trees = visibleComponents(config).stream().filter(JTree.class::isInstance)
            .map(JTree.class::cast).toList();
        if (trees.size()!=1) return false;
        JTree tree=trees.get(0);
        javax.swing.tree.TreeModel model=tree.getModel();
        Object root=model.getRoot();
        if(root==null || !"Configuration".equals(root.toString()))return false;
        List<javax.swing.tree.TreePath> paths=new ArrayList<>();
        findLockAndExit(model,new javax.swing.tree.TreePath(root),paths,0);
        if(paths.size()!=1)return false;
        tree.expandPath(paths.get(0).getParentPath());
        tree.setSelectionPath(paths.get(0));tree.scrollPathToVisible(paths.get(0));
        return true;
    }
    static void findLockAndExit(javax.swing.tree.TreeModel model,javax.swing.tree.TreePath path,
                                List<javax.swing.tree.TreePath> paths,int depth) {
        Object node=path.getLastPathComponent();
        if("Lock and Exit".equalsIgnoreCase(node.toString()))paths.add(path);
        if(depth>=3)return;
        for(int i=0;i<model.getChildCount(node);i++)
            findLockAndExit(model,path.pathByAddingChild(model.getChild(node,i)),paths,depth+1);
    }
    static String queueSessionClick(AbstractButton b,Window owner,String account) {
        if(b==null || !b.isEnabled() || !b.isShowing())return "session_restart_blocked";
        long submit=lastSubmit;
        EventQueue.invokeLater(() -> {
            if(submit==lastSubmit && account.equals(restartSettingsAccount) && sessionModeReady(account)
                && owner.isShowing() && b.isShowing() && b.isEnabled()
                && (gateway(owner) || sessionSettingsTitle(owner,account)))b.doClick(0);
        });
        return "session_restart_pending";
    }
    static String openSessionRestartMenu(String account) {
        List<Window> gateways=Arrays.stream(Window.getWindows()).filter(LoginAgent::gateway).toList();
        if(gateways.size()!=1)return "session_restart_blocked";
        Window main=gateways.get(0);
        AbstractButton configure=button(visibleComponents(main),Set.of("Configure"));
        if(configure==null || !configure.isEnabled())return "session_restart_blocked";
        JPopupMenu root=configure instanceof JMenu menu ? menu.getPopupMenu() : null;
        if(root==null)for(MenuElement e:MenuSelectionManager.defaultManager().getSelectedPath())
            if(e instanceof JPopupMenu popup && popup.getInvoker()==configure)root=popup;
        if(root==null || !root.isShowing()) {
            if(configure instanceof JMenu menu) {
                long submit=lastSubmit;
                EventQueue.invokeLater(() -> {
                    if(submit==lastSubmit && account.equals(restartSettingsAccount) && sessionModeReady(account)
                        && main.isShowing() && menu.isShowing() && menu.isEnabled())menu.setPopupMenuVisible(true);
                });
                return "session_restart_pending";
            }
            return queueSessionClick(configure,main,account);
        }
        JMenuItem settings=menuEntry(root,Set.of("Settings"));
        if(settings==null || settings instanceof JMenu)return "session_restart_blocked";
        restartMenuOpened=true;
        return queueSessionClick(settings,main,account);
    }
    static String cancelSessionRestart(String account) {
        // A cancelled or unrecognised layout is not success. Cancel only the
        // exact configuration window opened by this operation.
        if(account==null || !account.equals(restartSettingsAccount))return "session_restart_blocked";
        List<Window> configs=sessionConfigs();
        if(restartMenuOpened && configs.size()==1 && sessionSettingsTitle(configs.get(0),account)) {
            AbstractButton cancel=button(visibleComponents(configs.get(0)),Set.of("Cancel"));
            if(cancel!=null && cancel.isEnabled())cancel.doClick(0);
        }
        restartSettingsAccount="";restartSettingsStage=0;restartMenuOpened=false;
        return "session_restart_blocked";
    }
    static String sessionRestartStep(String account) {
        if(!sessionModeReady(account))return "session_restart_blocked";
        List<Window> configs=sessionConfigs();
        if(!restartSettingsAccount.isEmpty() && !restartSettingsAccount.equals(account))return "session_restart_blocked";
        if(configs.size()>1 || (!configs.isEmpty() && !sessionSettingsTitle(configs.get(0),account)))
            return "session_restart_blocked";
        if(restartSettingsAccount.isEmpty()) {
            if(!configs.isEmpty())return "session_restart_blocked";
            restartSettingsAccount=account;restartSettingsStage=0;restartMenuOpened=false;
        }
        if(configs.isEmpty()) {
            if(restartSettingsStage==2) {restartSettingsStage=3;restartMenuOpened=false;}
            else if(restartSettingsStage==4) {
                restartSettingsAccount="";restartSettingsStage=0;restartMenuOpened=false;
                return "session_restart_ready";
            }
            return openSessionRestartMenu(account);
        }
        if(!restartMenuOpened)return "session_restart_blocked";
        if(restartSettingsStage==2 || restartSettingsStage==4)return "session_restart_pending";
        Window config=configs.get(0);
        // Exact independent radio controls on the official Lock and Exit tab.
        List<Component> controls=visibleComponents(config);
        AbstractButton restart=button(controls,Set.of("Auto restart","Auto Restart","AutoRestart"));
        AbstractButton logoff=button(controls,Set.of("Auto logoff","Auto Logoff","Auto log off","Auto Log Off","AutoLogoff"));
        if(!(restart instanceof JToggleButton) || !(logoff instanceof JToggleButton)) {
            return selectLockAndExit(config)?"session_restart_pending":"session_restart_blocked";
        }
        if(restartSettingsStage==3) {
            if(!restart.isSelected() || logoff.isSelected())return "session_restart_blocked";
            AbstractButton cancel=button(controls,Set.of("Cancel"));
            if(cancel==null || !cancel.isEnabled())return "session_restart_blocked";
            restartSettingsStage=4;
            return queueSessionClick(cancel,config,account);
        }
        if(!restart.isSelected() || logoff.isSelected()) {
            if(!restart.isEnabled() || (restart.isSelected() && logoff.isSelected()))return "session_restart_blocked";
            return queueSessionClick(restart,config,account);
        }
        if(restartSettingsStage==0) {
            AbstractButton apply=button(controls,Set.of("Apply"));
            if(apply==null)return "session_restart_blocked";
            restartSettingsStage=1;
            if(apply.isEnabled())return queueSessionClick(apply,config,account);
        }
        AbstractButton ok=button(controls,Set.of("OK"));
        if(ok==null || !ok.isEnabled())return "session_restart_blocked";
        restartSettingsStage=2;
        return queueSessionClick(ok,config,account);
    }

    static String state() {
        if (rejection() != null) return "login_rejected";
        if (acknowledgePaperWarning()) return "awaiting_confirmation";
        Window window = loginWindow();
        if (window != null) {
            List<Component> components = visibleComponents(window);
            if (inlineRejected(components)) return "login_rejected";
            long users = components.stream().filter(c -> c instanceof JTextField && !(c instanceof JPasswordField)).count();
            long passwords = components.stream().filter(c -> c instanceof JPasswordField).count();
            boolean enabled = components.stream().filter(c -> c instanceof JTextField).allMatch(Component::isEnabled);
            if (!enabled) return "awaiting_confirmation";
            if (users == 1 && passwords == 1) return "login_ready";
            AbstractButton mode = button(components, Set.of("IB API", "TWS/API"));
            if (mode instanceof JToggleButton && !mode.isSelected()) return "login_ready";
            return "unsupported_layout";
        }
        return lastSubmit > 0 && System.currentTimeMillis() - lastSubmit < 180000 ? "awaiting_confirmation" : "window_starting";
    }

    static String login(String id, String user, String password, boolean paper) {
        if (id.equals(lastId)) return "awaiting_confirmation";
        long now = System.currentTimeMillis();
        while (!attempts.isEmpty() && now - attempts.peekFirst() > 300000) attempts.removeFirst();
        if (attempts.size() >= 3 || (lastSubmit > 0 && now - lastSubmit < 10000)) return "rate_limited";
        JDialog error = rejection();
        if (error != null) {
            AbstractButton dismiss = button(visibleComponents(error), Set.of("OK", "Close"));
            if (dismiss == null) return "unsupported_layout";
            dismiss.doClick(0);
        }
        Window window = loginWindow();
        if (window == null) return "window_starting";
        List<Component> components = visibleComponents(window);
        AbstractButton mode = button(components, Set.of("IB API", "TWS/API"));
        if (mode instanceof JToggleButton && !mode.isSelected()) mode.doClick(0);
        components = visibleComponents(window);
        // Select the requested trading mode explicitly. Submitting paper
        // credentials in live mode (or the reverse) is rejected by IBKR.
        // Paper must be provable (toggle selected, or a "Paper Log In"
        // submit); a form with no mode controls is the legacy live form.
        AbstractButton modeToggle = button(components,
            Set.of(paper ? "Paper Trading" : "Live Trading"));
        AbstractButton otherToggle = button(components,
            Set.of(paper ? "Live Trading" : "Paper Trading"));
        boolean paperSubmit = button(components, Set.of("Paper Log In")) != null;
        if (paper && modeToggle == null && !paperSubmit) return "unsupported_layout";
        if (!paper && modeToggle == null && (otherToggle != null || paperSubmit))
            return "unsupported_layout";
        // A plain Swing button has no persistent selected state. Click it
        // if transitioning, then require independent native mode evidence.
        if (modeToggle != null && (modeToggle instanceof JToggleButton toggle
                ? !toggle.isSelected() : paper != paperSubmit)) {
            if (!modeToggle.isEnabled()) return "unsupported_layout";
            modeToggle.doClick(0);
        }
        // Mode selection may replace the entire native login window.
        window = loginWindow();
        if (window == null) return "window_starting";
        components = visibleComponents(window);
        AbstractButton selected = button(components,
            Set.of(paper ? "Paper Trading" : "Live Trading"));
        AbstractButton opposite = button(components,
            Set.of(paper ? "Live Trading" : "Paper Trading"));
        boolean requestedSelected = selected instanceof JToggleButton toggle && toggle.isSelected();
        boolean oppositeSelected = opposite instanceof JToggleButton toggle && toggle.isSelected();
        boolean paperLabel = button(components, Set.of("Paper Log In")) != null;
        if (oppositeSelected || (selected instanceof JToggleButton && !requestedSelected)
                || (paper ? !requestedSelected && !paperLabel : paperLabel))
            return "unsupported_layout";
        List<JTextField> users = components.stream().filter(c -> c instanceof JTextField && !(c instanceof JPasswordField))
            .map(c -> (JTextField)c).filter(c -> c.isEnabled() && c.isEditable()).toList();
        List<JPasswordField> passwords = components.stream().filter(c -> c instanceof JPasswordField)
            .map(c -> (JPasswordField)c).filter(c -> c.isEnabled() && c.isEditable()).toList();
        AbstractButton submit = button(components, paper ? paperLoginLabels : loginLabels);
        if (users.size() != 1 || passwords.size() != 1 || submit == null) return "unsupported_layout";
        users.get(0).setText(user);
        passwords.get(0).setText(password);
        // Some official forms enable Log In only after both documents change.
        // A disabled button is recognisable, but must never count as a submit.
        if (!submit.isEnabled()) {
            passwords.get(0).setText(""); users.get(0).setText("");
            return "unsupported_layout";
        }
        // Dedupe before the actual action; a lost response is never a new login.
        lastId = id; lastSubmit = now; lastSubmitPaper = paper;
        liveSettingsAccount="";liveSettingsApplied=false;liveSettingsClosed=false;
        paperWarningAcknowledged = false; paperSettingsApplied = false; paperSettingsClosed = false;
        restartSettingsAccount="";restartSettingsStage=0;restartMenuOpened=false; attempts.addLast(now);
        submit.doClick(0);
        return "awaiting_confirmation";
    }
}
