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

// Legacy names are aliases for the same native engine.
const (
	// NativeAgentBinary is the C++ agent.
	NativeAgentBinary = "gaiacpp"
	// PythonAgentBinary and PythonAgentChoice are legacy aliases.
	PythonAgentBinary = "gaia-agent"
	PythonAgentChoice = "gaiapy"
	// NativeStdioFlag puts gaiacpp on the stdio protocol; without it the
	// program opens its own interactive session.
	NativeStdioFlag = "--stdio"
	// AgentEnv specifies gaiacpp by name or path.
	AgentEnv = "GAIA_TUI_AGENT"
)

// selfExecutable is os.Executable, swapped out by tests.
var selfExecutable = os.Executable

// IsNativeAgentBinary reports whether path names the C++ agent. Release assets
// carry a platform suffix (gaiacpp-windows-x64.exe), so a prefix counts.
func IsNativeAgentBinary(path string) bool {
	name := strings.ToLower(filepath.Base(path))
	name = strings.TrimSuffix(name, ".exe")
	return name == NativeAgentBinary || strings.HasPrefix(name, NativeAgentBinary+"-")
}

// gaiaHome is GAIA's home folder (gaiahome.Dir).
func gaiaHome() string { return gaiahome.Dir() }

// gaiaHomeBin is the bin folder of GAIA's home, where gaiacpp is downloaded.
func gaiaHomeBin() string {
	home := gaiaHome()
	if home == "" {
		return ""
	}
	return filepath.Join(home, "bin")
}

// FindNative locates gaiacpp, in the order the Agent UI's backend uses
// (native_flagship_candidates in src/gaia/daemon/sidecars/fetch.py): only the
// file NativePathEnv names when it is set, else the bin folder of GAIA's home (where the Agent UI
// downloads it), beside this program, PATH, then the flagship's install
// directory. It only finds; VerifyNative checks what was found before it is
// run. The in-repo build output is searched only when inRepo is
// set, which is for a user who asked for gaiacpp by name: unasked, a build left
// in whatever folder the terminal UI was started from must never be run.
//
// The install directory is searched by name alone. The sentinel Find demands
// exists because `gaia-agent` names two different programs; `gaiacpp` names one.
func FindNative(inRepo bool) Lookup {
	if explicit := nativePathOverride(); explicit != "" {
		l := Lookup{Looked: []string{explicit + " (" + NativePathEnv + ")"}}
		if isExecutableFile(explicit) {
			l.Path = absOr(explicit)
			l.PresenceOnly = presenceOnly(l.Path)
		}
		return l
	}

	installDir := InstallRoot()
	if installDir == "" {
		installDir = filepath.Join("~", ".gaia", "agents")
	}
	installDir = filepath.Join(installDir, FlagshipID)

	beside := ""
	if self, err := selfExecutable(); err == nil {
		beside = filepath.Dir(self)
	}
	homeBin := gaiaHomeBin()

	var l Lookup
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
		for _, candidate := range executableNames(NativeAgentBinary) {
			if p := filepath.Join(dir, candidate); isExecutableFile(p) {
				return p
			}
		}
		return ""
	}
	// First match wins. The places GAIA itself fills come before PATH.
	steps := []func() string{
		func() string { return inDir(homeBin) },
		func() string { return inDir(beside) },
		func() string {
			for _, candidate := range executableNames(NativeAgentBinary) {
				if p, err := exec.LookPath(candidate); err == nil {
					return p
				}
			}
			return ""
		},
		func() string { return installDirBinaryIn(InstallRoot(), FlagshipID, NativeAgentBinary) },
		func() string {
			if inRepo {
				return findBinaryInRepo(NativeAgentBinary)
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

// nativePathOverride is the file NativePathEnv names, or "" when it is unset.
func nativePathOverride() string { return strings.TrimSpace(os.Getenv(NativePathEnv)) }

func absOr(p string) string {
	if abs, err := filepath.Abs(p); err == nil {
		return abs
	}
	return p
}

// SelectFlagshipAgent resolves legacy names to gaiacpp. A path must name a native build.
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
	case choice == "", strings.EqualFold(name, NativeAgentBinary), strings.EqualFold(name, PythonAgentBinary), strings.EqualFold(name, PythonAgentChoice):
		l := FindNative(strings.EqualFold(name, NativeAgentBinary))
		if !l.Found() {
			// Not a MissingProgramError: that offers a download, which would not be used.
			if explicit := nativePathOverride(); explicit != "" {
				return "", fmt.Errorf("%w: %s names %s, which is not an executable file. "+
					"Correct the path or build %s there, or unset %s to use the one GAIA installed. See %s",
					ErrNoExecutable, NativePathEnv, explicit, NativeAgentBinary, NativePathEnv, AgentChoiceDocsURL)
			}
			return "", missingChoiceError(NativeAgentBinary, l)
		}
		if err := VerifyNative(l.Path); err != nil {
			return "", err
		}
		agent.useNative(l.Path)
		return "", nil

	case isPath(choice):
		if !IsNativeAgentBinary(choice) || !isExecutableFile(choice) {
			return "", fmt.Errorf("%s must point to an executable %s build. See %s", choice, NativeAgentBinary, AgentChoiceDocsURL)
		}
		if err := VerifyNative(absOr(choice)); err != nil {
			return "", err
		}
		agent.useNative(absOr(choice))
		return "", nil
	}
	return "", fmt.Errorf("%q is not an agent program the terminal UI knows. Use %s or a path to it. See %s", choice, NativeAgentBinary, AgentChoiceDocsURL)
}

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
				"so it is not safe to run. Re-run the GAIA installer (%s), or specify a path to gaiacpp. See %s",
			ErrNoExecutable, e.Binary, e.Lookup.Unverified, SentinelName, InstallerURL, AgentChoiceDocsURL)
	}
	return fmt.Sprintf(
		"%v: %s was asked for, but it is not on this machine.\nLooked in:  %s\n"+
			"Fix:        %s\n"+
			"look:       %s",
		ErrNoExecutable, e.Binary, strings.Join(e.Lookup.Looked, ", "), e.fix(), AgentChoiceDocsURL)
}

// fix is what to do about it. GAIA downloads gaiacpp itself; nothing else is.
func (e *MissingProgramError) fix() string {
	if e.Binary == NativeAgentBinary {
		return "install gaiacpp in one of those places or set " + NativePathEnv + " to its path"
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

// useNative puts the entry on gaiacpp. The transport is set too: an install
// record may have moved the flagship behind the daemon, which runs the Python
// agent, and gaiacpp is only ever a child of this program.
func (a *Agent) useNative(path string) {
	a.Transport = TransportSubprocess
	a.BinaryPath = path
	a.BinaryArgs = []string{NativeStdioFlag}
	a.CanonicalEvents = true
	a.Native = true
}
