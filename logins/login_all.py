"""All the YouTube logins in a row (skip any), then one deploy to go live."""
import _login

if __name__ == "__main__":
    done = []
    for key, (_, name) in _login.CHANNELS.items():
        answer = input(f"\nLog in to '{name}' now? [Y/n/q to stop] ").strip().lower()
        if answer == "q":
            break
        if answer in ("", "y", "yes") and _login.login(key):
            done.append(name)
    print(f"\nSaved logins: {', '.join(done) if done else 'none'}")
    if done and input("Deploy now so they go live? [Y/n] ").strip().lower() in ("", "y", "yes"):
        _login.deploy()
    _login.pause()
