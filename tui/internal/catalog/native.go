package catalog

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"

	"github.com/amd/gaia/tui/internal/gaiahome"
)

// The flagship has two programs behind it: the native C++ agent and the Python
// one. The terminal UI runs the Python agent unless the user chose gaiacpp,
// as the Agent UI and the daemon do.
const (
	// NativeAgentBinary is the C++ agent.
	NativeAgentBinary = "gaiacpp"
	// PythonAgentBinary is the Python flagship's stdio child.
	PythonAgentBinary = "gaia-agent"
	// PythonAgentChoice is the Python agent's name as a choice: the value
	// flagship_agent and /agent take. It is accepted wherever
	// PythonAgentBinary is, so one name works for every way of choosing.
	PythonAgentChoice = "gaiapy"
	// NativeStdioFlag puts gaiacpp on the stdio protocol; without it the
	// program opens its own interactive session.
	NativeStdioFlag = "--stdio"
	// AgentEnv names the agent program to run: NativeAgentBinary,
	// PythonAgentChoice or PythonAgentBinary, or a path to either. Unset leaves the saved choice,
	// else the Python agent.
	AgentEnv = "GAIA_TUI_AGENT"
)

// selfExecutable is os.Executable, swapped out by tests.
var selfExecutable = os.Executable

// NativeHarnessOf names the native harness path is a build of (gaiacpp, gaiacode),
// or "" for any other program. Release assets carry a platform suffix
// (gaiacpp-windows-x64.exe), so a prefix counts.
func NativeHarnessOf(path string) string {
	name := strings.ToLower(filepath.Base(path))
	name = strings.TrimSuffix(name, ".exe")
	for _, h := range Harnesses() {
		if h.Native && (name == h.Name || strings.HasPrefix(name, h.Name+"-")) {
			return h.Name
		}
	}
	return ""
}

// IsNativeAgentBinary reports whether path names a native harness.
func IsNativeAgentBinary(path string) bool { return NativeHarnessOf(path) != "" }

func isPythonAgentBinary(path string) bool {
	name := strings.ToLower(filepath.Base(path))
	return strings.TrimSuffix(name, ".exe") == PythonAgentBinary
}

// gaiaHome is GAIA's home folder. It mirrors gaia.home.gaia_home: GAIA_HOME,
// then GAIA_CONFIG_DIR, then ~/.gaia. Empty when no home directory can be found.
func gaiaHome() string {
	for _, name := range []string{"GAIA_HOME", "GAIA_CONFIG_DIR"} {
		if dir := strings.TrimSpace(os.Getenv(name)); dir != "" {
			return gaiahome.ExpandPath(dir)
		}
	}
	home, err := os.UserHomeDir()
	if err != nil || home == "" {
		return ""
	}
	return filepath.Join(home, ".gaia")
}

// gaiaHomeBin is the bin folder of GAIA's home, where gaiacpp is downloaded.
func gaiaHomeBin() string {
	home := gaiaHome()
	if home == "" {
		return ""
	}
	return filepath.Join(home, "bin")
}

// ExpandHome replaces a leading ~ with the user's home directory.
func ExpandHome(dir string) string {
	return gaiahome.ExpandUser(dir, os.UserHomeDir)
}

// FindNative locates gaiacpp, in the order the Agent UI's backend uses
// (native_flagship_candidates in src/gaia/daemon/sidecars/fetch.py): the file
// NativePathEnv names, the bin folder of GAIA's home (where the Agent UI
// downloads it), beside this program, PATH, then the flagship's install
// directory. A program downloaded with files of its own (gaiacode and its
// skills) sits in a folder named after it in that bin folder, looked in first. It only finds; VerifyNative checks what was found before it is
// run. The in-repo build output is searched only when inRepo is
// set, which is for a user who asked for gaiacpp by name: unasked, a build left
// in whatever folder the terminal UI was started from must never be run.
//
// The install directory is searched by name alone. The sentinel Find demands
// exists because `gaia-agent` names two different programs; `gaiacpp` names one.
func FindNative(inRepo bool) Lookup { return FindNativeHarness(NativeAgentBinary, inRepo) }

// FindNativeHarness is FindNative for the native harness called name, through its
// own path variable (NativePathEnvs).
func FindNativeHarness(name string, inRepo bool) Lookup {
	installDir := InstallRoot()
	if installDir == "" {
		installDir = filepath.Join("~", ".gaia", "agents")
	}
	installDir = filepath.Join(installDir, FlagshipID)

	beside := ""
	if self, err := selfExecutable(); err == nil {
		beside = filepath.Dir(self)
	}
	pathEnv := NativePathEnvs[name]
	explicit := ""
	if pathEnv != "" {
		explicit = strings.TrimSpace(os.Getenv(pathEnv))
	}
	homeBin := gaiaHomeBin()
	ownDir := ""
	if homeBin != "" && name != NativeAgentBinary {
		ownDir = filepath.Join(homeBin, name)
	}

	var l Lookup
	if explicit != "" {
		l.Looked = append(l.Looked, explicit+" ("+pathEnv+")")
	}
	if ownDir != "" {
		l.Looked = append(l.Looked, ownDir)
	}
	if homeBin != "" {
		l.Looked = append(l.Looked, homeBin)
	}
	if beside != "" {
		l.Looked = append(l.Looked, beside)
	}
	l.Looked = append(l.Looked, "your PATH", installDir)
	if inRepo {
		l.Looked = append(l.Looked, repoBuildDir)
	}

	inDir := func(dir string) string {
		if dir == "" {
			return ""
		}
		for _, candidate := range executableNames(name) {
			if p := filepath.Join(dir, candidate); isExecutableFile(p) {
				return p
			}
		}
		return ""
	}
	// First match wins. The places GAIA itself fills come before PATH.
	steps := []func() string{
		func() string {
			// A build of another known harness is not this one, whatever the variable says.
			if other := NativeHarnessOf(explicit); other != "" && other != name {
				return ""
			}
			if explicit != "" && isExecutableFile(explicit) {
				return explicit
			}
			return ""
		},
		func() string { return inDir(ownDir) },
		func() string { return inDir(homeBin) },
		func() string { return inDir(beside) },
		func() string {
			for _, candidate := range executableNames(name) {
				if p, err := exec.LookPath(candidate); err == nil {
					return p
				}
			}
			return ""
		},
		func() string { return installDirBinaryIn(InstallRoot(), FlagshipID, name) },
		func() string {
			if inRepo {
				return findBinaryInRepo(name)
			}
			return ""
		},
	}
	for _, step := range steps {
		if found := step(); found != "" {
			l.Path = absOr(found)
			l.PresenceOnly = presenceOnly(l.Path)
			return l
		}
	}
	return l
}

func absOr(p string) string {
	if abs, err := filepath.Abs(p); err == nil {
		return abs
	}
	return p
}

// SelectFlagshipAgent decides which program the flagship entry runs.
//
// An empty choice runs the Python agent, even beside an installed gaiacpp: a
// copy the user never picked must not take away flags only the Python agent
// has. A named choice is a demand: when that program is not
// on the machine this fails, saying where it looked, and never runs the other
// one. The returned notice, when not empty, is something the user must be told
// about how their choice was honoured.
func (c *Catalog) SelectFlagshipAgent(choice string) (notice string, err error) {
	agent := c.Get(FlagshipID)
	if agent == nil {
		return "", fmt.Errorf("the catalog has no %q entry, so there is no agent to select", FlagshipID)
	}
	choice = strings.TrimSpace(choice)
	name := choice
	if runtime.GOOS == "windows" && !isPath(choice) && strings.EqualFold(filepath.Ext(choice), ".exe") {
		name = choice[:len(choice)-len(".exe")]
	}
	switch {
	case choice == "":
		return "", nil

	case NativeHarness(strings.ToLower(name)):
		harness := strings.ToLower(name)
		if !HarnessRunnable(harness) {
			return "", fmt.Errorf("%s isn't available in this version of the GAIA TUI yet. Use %s or %s. See %s",
				harness, PythonAgentChoice, NativeAgentBinary, AgentChoiceDocsURL)
		}
		l := FindNativeHarness(harness, true)
		if !l.Found() {
			return "", missingChoiceError(harness, l)
		}
		if err := VerifyNative(l.Path); err != nil {
			return "", err
		}
		agent.useNative(harness, l.Path)
		return "", nil

	case strings.EqualFold(name, PythonAgentBinary), strings.EqualFold(name, PythonAgentChoice):
		if agent.Transport == TransportDaemon {
			// The install record put the Python agent behind the daemon; the
			// file of that name in the install directory is its HTTP sidecar,
			// which must not be spawned as a stdio child.
			return DaemonPythonNotice, nil
		}
		l := Find(PythonAgentBinary, FlagshipID)
		if !l.Found() {
			asked := PythonAgentBinary
			if strings.EqualFold(name, PythonAgentChoice) {
				asked = PythonAgentChoice + " (the " + PythonAgentBinary + " program)"
			}
			return "", missingChoiceError(asked, l)
		}
		agent.BinaryPath = l.Path
		return "", nil

	case isPath(choice):
		if !isExecutableFile(choice) {
			return "", fmt.Errorf(
				"the agent program %s was asked for, but it is not an executable file. "+
					"Fix the path, or name %s or %s to have it found for you. "+
					"See %s", choice, NativeAgentBinary, PythonAgentChoice, AgentChoiceDocsURL)
		}
		switch {
		case IsNativeAgentBinary(choice):
			if h := NativeHarnessOf(choice); !HarnessRunnable(h) {
				return "", fmt.Errorf("%s is a build of %s, which isn't available in this version of the GAIA TUI yet. "+
					"Use %s or %s. See %s", choice, h, PythonAgentChoice, NativeAgentBinary, AgentChoiceDocsURL)
			}
			if err := VerifyNative(absOr(choice)); err != nil {
				return "", err
			}
			agent.useNative(NativeHarnessOf(choice), absOr(choice))
		case isPythonAgentBinary(choice):
			// A path is one particular program: the terminal UI runs it
			// itself, whatever route the install record chose.
			agent.Transport = TransportSubprocess
			agent.BinaryPath = absOr(choice)
		default:
			return "", fmt.Errorf(
				"%s is neither %s nor %s, so the terminal UI cannot tell which protocol it speaks. "+
					"Point at one of those two programs. See %s",
				choice, NativeAgentBinary, PythonAgentBinary, AgentChoiceDocsURL)
		}
		return "", nil
	}
	return "", fmt.Errorf(
		"%q is not an agent program the terminal UI knows. Use %s, %s (or %s), or a path to one of them. See %s",
		choice, NativeAgentBinary, PythonAgentChoice, PythonAgentBinary, AgentChoiceDocsURL)
}

// DaemonPythonNotice tells a user who named Full-featured, the Python agent
// (gaiapy or gaia-agent), that on their install it is reached through the
// daemon rather than spawned.
var DaemonPythonNotice = "[!] You asked for " + HarnessLabel(PythonAgentChoice) + " (the Python agent). " +
	"On this install it runs through the GAIA background service, so that is what answers. To run one particular " +
	PythonAgentBinary + " program instead, give its full path."

// AgentChoiceDocsURL explains which agent program the terminal UI runs.
const AgentChoiceDocsURL = "https://amd-gaia.ai/docs/guides/tui"

// MissingProgramError is a named agent program that is not on this machine.
type MissingProgramError struct {
	Binary string
	Lookup Lookup
}

func (e *MissingProgramError) Unwrap() error { return ErrNoExecutable }

func (e *MissingProgramError) Error() string {
	if e.Lookup.Unverified != "" {
		return fmt.Sprintf(
			"%v: %s was asked for, and %s is there, but its install is unfinished (no %s), "+
				"so it is not safe to run. Re-run the GAIA installer (%s), or ask for the other agent program. See %s",
			ErrNoExecutable, e.Binary, e.Lookup.Unverified, SentinelName, InstallerURL, AgentChoiceDocsURL)
	}
	return fmt.Sprintf(
		"%v: %s was asked for, but it is not on this machine.\nLooked in:  %s\n"+
			"Fix:        %s\n"+
			"look:       %s",
		ErrNoExecutable, e.Binary, strings.Join(e.Lookup.Looked, ", "), e.fix(), AgentChoiceDocsURL)
}

// fix is what to do about it. GAIA downloads the native programs itself;
// nothing else is.
func (e *MissingProgramError) fix() string {
	if NativeHarness(e.Binary) {
		return "start GAIA without that request and choose " + e.Binary +
			" with /agent, which downloads it; or put a build of your own in one of those places"
	}
	return "install it in one of those places, or drop the request to run the agent that is installed"
}

func missingChoiceError(binary string, l Lookup) error {
	return &MissingProgramError{Binary: binary, Lookup: l}
}

// ForFlagship builds the catalog from what is installed, with the flagship on
// the agent program choice names. See SelectFlagshipAgent for choice.
func ForFlagship(choice string) (*Catalog, string, error) {
	cat := NewCatalog()
	cat.DiscoverBinaries()
	notice, err := cat.SelectFlagshipAgent(choice)
	if err != nil {
		return nil, "", err
	}
	return cat, notice, nil
}

// useNative puts the entry on native harness name. The transport is set too: an
// install record may have moved the flagship behind the daemon, which runs the
// Python agent, and a native harness is only ever a child of this program.
func (a *Agent) useNative(name, path string) {
	a.Harness = name
	a.Transport = TransportSubprocess
	a.BinaryPath = path
	a.BinaryArgs = []string{NativeStdioFlag}
	a.CanonicalEvents = true
	a.Native = true
}
