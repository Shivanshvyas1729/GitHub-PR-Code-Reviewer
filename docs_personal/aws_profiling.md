# AWS Named Profiles: Complete Cheat Sheet & Guide

A structured, copy-paste-ready reference for managing multiple AWS accounts, projects, and credentials on a single machine.

---

## ⚡ Quick Reference (Copy & Grab)

| Task | Command / Action | Shell / Platform |
| :--- | :--- | :--- |
| **List All Profiles** | `aws configure list-profiles` | All shells |
| **View Active Credentials & Profile** | `aws configure list` | All shells |
| **Inspect a Specific Profile** | `aws configure list --profile <name>` | All shells |
| **Verify Active IAM Identity** | `aws sts get-caller-identity` | All shells |
| **Create / Update Profile** | `aws configure --profile <name>` | All shells |
| **One-Off Command with Profile** | `aws <command> --profile <name>` | All shells |
| **Switch Profile (CMD)** | `set AWS_PROFILE=<name>` | Windows Command Prompt |
| **Switch Profile (PowerShell)** | `$env:AWS_PROFILE="<name>"` | Windows PowerShell |
| **Switch Profile (Bash / Zsh)** | `export AWS_PROFILE="<name>"` | Git Bash / Linux / macOS |
| **Reset to Default (CMD)** | `set AWS_PROFILE=` | Windows Command Prompt |
| **Reset to Default (PowerShell)** | `$env:AWS_PROFILE=""` | Windows PowerShell |
| **Reset to Default (Bash)** | `unset AWS_PROFILE` | Git Bash / Linux / macOS |
| **Delete Profile (CLI v2)** | `aws configure --profile <name> wizard delete` | All shells |
| **Delete Profile (Manual)** | `notepad %USERPROFILE%\.aws\credentials` | Windows Run / CMD |

---

## 1. 🎯 Why Use Named Profiles?

Instead of constantly overwriting your default credentials with `aws configure` when switching between projects or client accounts, AWS allows you to save credentials under unique names.

* **Account Isolation:** Keep project credentials separated (e.g., `current_project`, `older_project`, `github_code_reviewer`).
* **Zero Key Re-entry:** Enter IAM keys once; AWS stores them locally in your credentials file.
* **Instant Switching:** Seamlessly pivot between accounts without modifying project code or environment setups.

---

## 2. 🛠️ Creating & Configuring Profiles

Run the configure command specifying a `--profile` name:

```cmd
aws configure --profile github_code_reviewer
aws configure --profile older_project
```

### Interactive Prompt Example:
```text
AWS Access Key ID [None]: AKIAIOSFODNN7EXAMPLE
AWS Secret Access Key [None]: wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY
Default region name [None]: us-east-1
Default output format [None]: json
```

> [!TIP]
> You only need to perform this setup **once** per profile. AWS securely stores the keys locally in `%USERPROFILE%\.aws\credentials`.

---

## 3. 🔄 How to Switch Between Profiles

### Method A: The `--profile` Flag *(Best for one-off commands)*
Add the `--profile` flag to any AWS CLI command to execute it under that specific profile without changing terminal state.

```cmd
# Check S3 in github_code_reviewer
aws s3 ls --profile github_code_reviewer

# Check S3 in older project
aws s3 ls --profile older_project
```

---

### Method B: Session Environment Variable *(Best for active work sessions)*
Set `AWS_PROFILE` in your terminal session. All subsequent AWS commands in that window will automatically use those credentials.

#### 🪟 Windows Command Prompt (CMD)
```cmd
:: Switch to your profile
set AWS_PROFILE=github_code_reviewer

:: Switch to another profile
set AWS_PROFILE=older_project

:: Reset back to default
set AWS_PROFILE=
```

#### 💻 Windows PowerShell
```powershell
# Switch to your profile
$env:AWS_PROFILE = "github_code_reviewer"

# Switch to another profile
$env:AWS_PROFILE = "older_project"

# Reset back to default
$env:AWS_PROFILE = ""
# Or: Remove-Item env:\AWS_PROFILE
```

#### 🐧 Git Bash / Linux / macOS
```bash
# Switch to your profile
export AWS_PROFILE="github_code_reviewer"

# Switch to another profile
export AWS_PROFILE="older_project"

# Reset back to default
unset AWS_PROFILE
```

> [!NOTE]
> Environment variables set this way only apply to the **current terminal window**. Closing the window automatically resets back to your `default` profile.

---

## 4. 🔍 Viewing Profiles & Verifying Active Credentials

### 1. How to List All Saved Profiles
To see all profiles currently configured on your computer:
```cmd
aws configure list-profiles
```
**Example Output:**
```text
default
github_code_reviewer
older_project
```

---

### 2. How to View Currently Active Profile & Credentials
To check which profile is active in your terminal, which access keys are loaded, and where they are loaded from:
```cmd
aws configure list
```

**Sample Output:**
```text
      Name                    Value             Type    Location
      ----                    -----             ----    --------
   profile             github_code_reviewer              env    ['AWS_PROFILE', 'AWS_DEFAULT_PROFILE']
access_key     ****************XMPL shared-credentials-file    
secret_key     ****************KEYX shared-credentials-file    
    region                us-east-1      config-file    ~/.aws/config
```

---

### 3. Verify Active Identity with STS
Verify which AWS Account ID and IAM User your current terminal is communicating with:
```cmd
aws sts get-caller-identity
```
**Sample Output:**
```json
{
    "UserId": "AIDAS6OEXAMPLEUSER",
    "Account": "123456789012",
    "Arn": "arn:aws:iam::123456789012:user/developer-name"
}
```

---

### 4. Inspect a Specific Profile Directly
```cmd
aws configure list --profile github_code_reviewer
```

### 5. Check AWS CLI Version
```cmd
aws --version
```
*(AWS CLI v2 output begins with `aws-cli/2.x.x`)*

---

## ⚠️ Common Pitfall: Why is `aws configure` showing `[None]` after setting `AWS_PROFILE`?

If you ran:
```cmd
set AWS_PROFILE=get_reviewer
aws configure
```
And saw:
```text
AWS Access Key ID [None]:
```

Here is why this happens and how to fix it:

### 1. Typo in the Profile Name
Check your saved profile names using `aws configure list-profiles`.
* If you saved the profile as `github_code_reviewer` (with underscores), but typed `set AWS_PROFILE=github-code-reviewer` (with hyphens), AWS looks for a profile named `github-code-reviewer`.
* Since `github-code-reviewer` does not exist in your credentials file, AWS assumes you are creating a brand new profile and shows `[None]`.

**Fix:**
```cmd
:: 1. Check the exact profile names saved on your machine:
aws configure list-profiles

:: 2. Set the exact matching name:
set AWS_PROFILE=github_code_reviewer
```

### 2. `aws configure` vs `aws configure list`
* **`aws configure`** is an **interactive editor**: it asks you to input or overwrite keys. It does not display your saved secret keys.
* **`aws configure list`** is the **viewer**: it inspects and prints the active profile, masked key preview (`***XMPL`), region, and config source.

**Fix:** To view your active credentials, run:
```cmd
aws configure list
```

### 3. You don't need to run `aws configure` after switching
Once you run `set AWS_PROFILE=github_code_reviewer`, the switch is **already complete**! You do not need to run `aws configure` again. You can immediately run your AWS commands:
```cmd
aws s3 ls
# or verify with:
aws sts get-caller-identity
```

---

## 5. 🗑️ Deleting or Removing a Profile

### Option 1: Direct File Edit (Recommended - Cleanest)
Completely removes both the profile name and its keys from your machine.

1. Open your credentials file:
   ```cmd
   notepad %USERPROFILE%\.aws\credentials
   ```
2. Locate and delete the target block:
   ```ini
   [older_project]
   aws_access_key_id = AKIA...
   aws_secret_access_key = wJalr...
   ```
3. *(Optional)* If you set regions or output preferences, check the config file as well:
   ```cmd
   notepad %USERPROFILE%\.aws\config
   ```
   Remove:
   ```ini
   [profile older_project]
   region = us-east-1
   output = json
   ```
4. Save (`Ctrl + S`) and close.

---

### Option 2: AWS CLI v2 Wizard Command
If you are on AWS CLI version 2, use the built-in deletion wizard:
```cmd
aws configure --profile older_project wizard delete
```

---

### Option 3: Wipe Keys Only (Retains Profile Header)
To clear credentials while leaving the profile section intact:
```cmd
aws configure set aws_access_key_id "" --profile older_project
aws configure set aws_secret_access_key "" --profile older_project
```
> [!WARNING]
> This command blanks out the keys, but `[older_project]` remains registered in your file and will continue to appear in `aws configure list-profiles`. Use **Option 1** or **Option 2** for full deletion.

---

## 6. 📁 AWS Configuration Files Structure

AWS CLI stores all configurations in standard plain-text INI files inside your user profile directory:
* **Windows:** `C:\Users\<YourUsername>\.aws\`
* **Linux/macOS:** `~/.aws/`

### `credentials` File (`%USERPROFILE%\.aws\credentials`)
Contains sensitive authentication keys:
```ini
[default]
aws_access_key_id = AKIAIOSFODNN7EXAMPLE
aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY

[github_code_reviewer]
aws_access_key_id = AKIAIOSFODNN7EXAMPLE2
aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY2

[older_project]
aws_access_key_id = AKIAIEXAMPLEOLDERKEY
aws_secret_access_key = 5b4xL9zRk3vQ1wP7yT2mC0aE4sF6hEXAMPLEKEY
```

### `config` File (`%USERPROFILE%\.aws\config`)
Contains non-sensitive defaults (region, output formats):
```ini
[default]
region = us-east-1
output = json

[profile github_code_reviewer]
region = us-east-1
output = json

[profile older_project]
region = ap-south-1
output = table
```
> [!NOTE]
> In the `credentials` file, profiles use `[profile_name]`. In the `config` file, non-default profiles use `[profile profile_name]`.

---

## 7. ❓ Frequently Asked Questions

<details>
<summary><b>Why does <code>aws configure</code> show <code>[None]</code> after setting <code>AWS_PROFILE</code>?</b></summary>

1. **Typo in profile name:** If the name doesn't exactly match a profile in `aws configure list-profiles`, AWS considers it an unconfigured profile.
2. **Wrong command:** `aws configure` is for typing new keys. To *view* active keys, use `aws configure list`.
3. **Redundant step:** After `set AWS_PROFILE=<name>`, your session is already active. You don't need to run `aws configure`.
</details>

<details>
<summary><b>Do I have to remember or re-enter my keys when switching?</b></summary>

**No.** You only enter keys once during `aws configure --profile <name>`. AWS saves them to your local `.aws/credentials` file. When you set `AWS_PROFILE`, the AWS CLI looks up the keys automatically in the background.
</details>

<details>
<summary><b>What happens to my active profile if I close my terminal?</b></summary>

The environment variable `AWS_PROFILE` is local to that terminal session. When you close the terminal, it disappears. Re-opening a new terminal defaults back to the `[default]` profile unless you set `AWS_PROFILE` again.
</details>

<details>
<summary><b>What if no profile is specified?</b></summary>

Whenever no `--profile` argument or `AWS_PROFILE` environment variable is defined, all AWS commands automatically execute against credentials listed under `[default]`.
</details>

---

## 8. 📚 Appendix: Git & Unix Shell on Windows (Git Bash)

For developers running AWS CLI commands within Unix-like environments on Windows:

| Component | Role | Description |
| :--- | :--- | :--- |
| **Git** | Version Control | Distributed VCS created by Linus Torvalds for tracking code changes. |
| **Bash** | Command Shell | Standard Unix command language shell native to Linux and macOS. |
| **Git Bash** | Windows Terminal Emulator | Package that provides Bash emulation on Windows, supporting Unix utilities (`ls`, `grep`, `export`, `cat`) alongside Git and AWS CLI. |

### Running AWS Profile Commands in Git Bash:
```bash
# Set active profile for Git Bash session
export AWS_PROFILE="github_code_reviewer"

# View active configuration
aws configure list

# Verify caller identity
aws sts get-caller-identity

# Clear profile back to default
unset AWS_PROFILE
```