function _ssh_with_temporary_unlocked_keys --description "SSH with temporary unlocked key copies"
    set -l unlocked_keys (_ssh_unlock_identities $argv)
    or return $status

    set -l identity_options
    for unlocked_key in $unlocked_keys
        set -a identity_options -o "IdentityFile=$unlocked_key"
    end

    command ssh -o AddKeysToAgent=no -o UseKeychain=no $identity_options $argv
end
