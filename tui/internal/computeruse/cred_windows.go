// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package computeruse

import (
	"errors"
	"fmt"
	"unicode/utf16"
	"unsafe"

	"golang.org/x/sys/windows"
)

const credentialStore = true

const (
	credTypeGeneric         = 1
	credPersistEnterprise   = 3 // what Python's keyring writes
	errNotFound             = windows.Errno(1168)
	maxCredentialBlobLength = 512
)

var (
	advapi32   = windows.NewLazySystemDLL("advapi32.dll")
	credReadW  = advapi32.NewProc("CredReadW")
	credWriteW = advapi32.NewProc("CredWriteW")
	credDelete = advapi32.NewProc("CredDeleteW")
	credFree   = advapi32.NewProc("CredFree")
)

// credential is CREDENTIALW.
type credential struct {
	Flags              uint32
	Type               uint32
	TargetName         *uint16
	Comment            *uint16
	LastWritten        windows.Filetime
	CredentialBlobSize uint32
	CredentialBlob     *byte
	Persist            uint32
	AttributeCount     uint32
	Attributes         uintptr
	TargetAlias        *uint16
	UserName           *uint16
}

// readTarget returns one generic credential's user and secret, as UTF-16LE text.
func readTarget(target string) (user, secret string, found bool, err error) {
	name, err := windows.UTF16PtrFromString(target)
	if err != nil {
		return "", "", false, err
	}
	var got *credential
	ok, _, callErr := credReadW.Call(uintptr(unsafe.Pointer(name)), credTypeGeneric, 0, uintptr(unsafe.Pointer(&got)))
	if ok == 0 {
		if errors.Is(callErr, errNotFound) {
			return "", "", false, nil
		}
		return "", "", false, fmt.Errorf("Windows Credential Manager: %w", callErr)
	}
	defer credFree.Call(uintptr(unsafe.Pointer(got)))
	if got.CredentialBlobSize > maxCredentialBlobLength || got.CredentialBlobSize%2 != 0 {
		return "", "", false, fmt.Errorf("the %s entry in Windows Credential Manager is not text", target)
	}
	units := make([]uint16, got.CredentialBlobSize/2)
	blob := unsafe.Slice(got.CredentialBlob, got.CredentialBlobSize)
	for i := range units {
		units[i] = uint16(blob[2*i]) | uint16(blob[2*i+1])<<8
	}
	return windows.UTF16PtrToString(got.UserName), string(utf16.Decode(units)), true, nil
}

// readCredential is the saved level as Python's keyring reads it: the entry
// named for the service when its user matches, else the compound one.
func readCredential() (string, bool, error) {
	base, err := credentialTarget()
	if err != nil {
		return "", false, err
	}
	for _, target := range []string{base, CredentialUser + "@" + base} {
		user, secret, found, err := readTarget(target)
		if err != nil {
			return "", false, err
		}
		if found && user == CredentialUser {
			return secret, true, nil
		}
	}
	return "", false, nil
}

func writeCredential(target, secret string) error {
	name, err := windows.UTF16PtrFromString(target)
	if err != nil {
		return err
	}
	user, err := windows.UTF16PtrFromString(CredentialUser)
	if err != nil {
		return err
	}
	units := utf16.Encode([]rune(secret))
	blob := make([]byte, 2*len(units))
	for i, u := range units {
		blob[2*i], blob[2*i+1] = byte(u), byte(u>>8)
	}
	cred := credential{
		Type:               credTypeGeneric,
		TargetName:         name,
		CredentialBlobSize: uint32(len(blob)),
		Persist:            credPersistEnterprise,
		UserName:           user,
	}
	if len(blob) > 0 {
		cred.CredentialBlob = &blob[0]
	}
	ok, _, callErr := credWriteW.Call(uintptr(unsafe.Pointer(&cred)), 0)
	if ok == 0 {
		return fmt.Errorf("Windows Credential Manager: %w", callErr)
	}
	return nil
}

// deleteCredential removes one entry; tests use it on their own throwaway target.
func deleteCredential(target string) error {
	name, err := windows.UTF16PtrFromString(target)
	if err != nil {
		return err
	}
	ok, _, callErr := credDelete.Call(uintptr(unsafe.Pointer(name)), credTypeGeneric, 0)
	if ok == 0 && !errors.Is(callErr, errNotFound) {
		return fmt.Errorf("Windows Credential Manager: %w", callErr)
	}
	return nil
}
