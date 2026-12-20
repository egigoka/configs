function _ssh_unlock_identities --description "Unlock temporary SSH key copies for ssh -G args and print their paths"
    set -l unlocked_dir "$HOME/.ssh/.unlocked"
    command mkdir -p -m 700 "$unlocked_dir"

    # Resolve the identities selected by ~/.ssh/config for this invocation.
    # Existing private keys are copied and decrypted once per unlocked session.
    for identity in (command ssh -G $argv 2>/dev/null | string match -r '^identityfile .+' | string replace 'identityfile ' '')
        set identity (string replace -r '^~/' "$HOME/" -- "$identity")
        # Never trust a config pointing at the unlocked copy: it vanishes on
        # lock/sleep. Map back to the locked original so this self-heals.
        set identity (string replace "$unlocked_dir/" "$HOME/.ssh/" -- "$identity")
        test -f "$identity"; or continue

        set -l key_name (path basename "$identity")
        set -l unlocked_key "$unlocked_dir/$key_name"

        if not test -f "$unlocked_key"
            echo "Unlocking $key_name..." >&2
            set -l temporary_key (command mktemp "$unlocked_dir/.$key_name.XXXXXX")
            or return 1

            command cp "$identity" "$temporary_key"
            and command chmod 600 "$temporary_key"
            and command ssh-keygen -p -f "$temporary_key" -N "" >&2
            set -l keygen_status $status
            if test $keygen_status -ne 0
                command rm -f "$temporary_key"
                return $keygen_status
            end

            command mv "$temporary_key" "$unlocked_key"
            or return 1
        end

        echo "$unlocked_key"
    end
end
