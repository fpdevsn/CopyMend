# CopyMend user guide

English · [繁體中文](guide.zh-TW.md)

CopyMend does three things for one very large file: it keeps every copy identical, confirms from time to time that nothing is damaged, and repairs what is.

There is nothing to install. Extract the whole of `CopyMend_V1.0_win64.zip` first, then run `CopyMend_V1.0.exe` in the extracted folder. Keep the exe and the `_internal` folder next to it together; one does not work without the other.

Next to the exe the program creates two folders, `manifests` and `logs`, and a `settings.json`. Apart from that, it writes only to the places you choose.

This guide is also inside the program: press **User guide** at the bottom left of the window. In a narrow window without the list on the left, it is under **About** in Settings. You can keep it open while a job is running.

You can change the language at the bottom left of the window or in Settings. The names and formats of the files it writes are always in English, whatever the language.

---

## Three things to know first

**Colors**

| Color | Meaning |
|---|---|
| Green | A source, or an intact part. Files in a green box are only read |
| Orange | Will be written to, or has just been repaired |
| Red | Differs from the manifest, cannot be read, or failed |
| Thin blue line | Progress of reading back what was written |
| Gray | Not read yet |

Before you start, take one look: **are the files in the green and the orange box the right way round?**

**Manifest**: the "fingerprint" of a file, a text file that you can open and read. The program uses it to tell where a copy is damaged and whether a replacement is correct. Every sync creates one in the `manifests` folder. It contains no file names, no paths and no passwords.

**Version ID**: the 8 characters shown with every manifest, for example `357c1e93`. If anything in the file changes, the ID changes too.

---

## Everyday use

### When the file has changed

1. Close or unmount the file first. If it is a virtual disk or a VeraCrypt container, for example, dismount it.
2. Open **Sync**. Put the up-to-date file in the green box and the other copies in the orange boxes. You can drag files into the window.
3. Press **Start comparing**. **Compare only** is on at every start, so this step does not change any file.
4. Look at how much each target differs. If that looks right, press **Switch to write mode**. This only changes the mode; nothing is written yet.
5. Press **Start sync**. Check the full paths and the direction in the confirmation window, then start.
6. Wait for "Sync finished. All targets are identical to the source."

Only the parts that differ are written, but every copy is read in full twice. With several terabytes this takes many hours. You can press Cancel at any time and run it again later.

**How long it takes**: as an example, for a file of about 6 TB on ordinary hard drives, a sync took about 33 hours, and making and verifying encrypted RAR pieces took about 38 hours. The author measured this with an earlier version that processes data in the same way. Your times depend on the speed of your drives.

### When the file has not changed

Do this once or twice a year:

1. Open **Check** and add all copies. Copies on different drives are checked at the same time.
2. If every copy is reported as intact, you are done.

### The first time

On the **Sync** page, choose only a source, leave the targets empty, and press **Create manifest**.

## Mounting can change the file

When an encrypted container or a virtual disk is mounted with write access, Windows may write its own records into it, even if you change nothing. A single changed byte gives the whole file a completely different BLAKE3 and MD5, and **Check** lists the blocks that differ from the manifest. This does not have to mean that the drive is failing.

**How to avoid it**

- Set every copy to read-only: right-click the file, choose Properties and select **Read-only**. VeraCrypt then mounts the container as read-only by itself.
- Or choose read-only when you mount it. In VeraCrypt, select **Mount volume as read-only** in the mount options. Disk Management in Windows also offers **Read-only** when you attach a virtual disk.
- Before a sync or a repair, clear **Read-only** on the **targets**, and set it again afterwards. The source can stay read-only all the time.

**It has already been mounted, and the check shows differences**

- **It holds nothing new that you want to keep**: use **Repair** or **Sync** to make it identical to the other copies again.
- **It holds something new that you want to keep**: do not repair it, because a repair would undo the change. Use this copy as the source of a **Sync**. That updates the other copies and creates a new manifest.

Do not rely on the modification time to tell whether the file has changed. By default, VeraCrypt keeps the original modification time of the container file, even after its content has changed.

## One copy is damaged

![The Check page with one intact copy and one that differs from the manifest](images/check.png)

1. Open **Check**. Add the damaged copy and one or two others.
2. The result lists where the damage is, and which copy is good at the same place.
3. Think first: was this file mounted or changed after the manifest was made? If so, blocks that differ are not necessarily damaged. Read [Mounting can change the file](#mounting-can-change-the-file) first. Only blocks that cannot be read may be bad sectors.
4. If you want the content that the manifest recorded, press **Repair file …**. The fields are filled in for you. Press **Start repair**.
5. The confirmation window shows when the manifest was created and when the file was last modified. It also reminds you that the differences may be your new content, and that repairing brings the old content back. Check all of this, then start.
6. "Repair finished" means that the whole file was read again and matches the manifest.

![The confirmation window before a repair](images/repair.png)

If a file is only longer than the manifest says and everything else matches, no source is needed. The program asks you first and then cuts off the rest.

Two copies that are damaged in different places can repair each other. Where no good content can be found, the program leaves the file as it is.

> **Do not repair your only copy in place.** Repair overwrites parts of that file. If it is the only one left, first use **Restore** to build a complete file on another drive. Once that says "Restore finished", deal with the old one.

> **After you change the file, repair with the new manifest.** Repair changes the file to what the manifest recorded. With an old manifest, it puts the old content back. Run **Sync** first to get a new one.

The program may ask you first:

- **The beginning and the end both differ.** This is usually not damage. The file was changed after the manifest was made (for example, the password of an encrypted container), or the wrong manifest was chosen. If you are not sure, choose **Back**. Nothing in the file will change.
- **The beginning or the end cannot be read.** It is not certain that this is the same version, so the program asks too.
- **Very many blocks differ.** Real damage usually affects only a few blocks. Make sure you chose the right file and the right manifest.
- **Cannot be read (possibly bad sectors).** Replace that drive even if the repair succeeds.

**A whole drive has failed and you have a new one**: use **Restore**, with another copy as the source and the new drive as the destination.

## Keep a copy in the cloud

1. Open **Split**. Choose a manifest, an intact copy and an output folder.
2. Choose the format:

| | Direct split (default) | Encrypted RAR |
|---|---|---|
| Needs WinRAR | No | Yes, your own copy, 7.23 or later |
| Encryption | **None** | Yes, file names are hidden too |
| Recovery record | **None** | Yes, can repair some damage |
| Joining | 7-Zip and other tools, CopyMend is not needed | Needs the password |

   Anyone who gets directly split pieces can read them, unless the original file is itself encrypted. To join them, see [Join the pieces without CopyMend](#join-the-pieces-without-copymend).

3. Choose a **name of the pieces**. A preview is shown below it.
4. If the drive is too small for all pieces, make only some of them, for example `1-50`.
5. For RAR, enter the password twice. Press **Start split**.
6. Upload the finished files together with the `.md5` file. Before you delete the local ones, make sure that they arrived intact: download them again and use **Only check whether the pieces are intact** on the **Restore** page, or compare their MD5 if your cloud service shows it. Then make the next batch.

If you run the same range again, pieces that were verified earlier and have not changed are skipped, and the program says that they were not read again this time. To confirm them again, choose **Only check whether the pieces are intact** on the **Restore** page.

### Join the pieces without CopyMend

Directly split pieces can be joined with the free 7-Zip:

1. Put all pieces in one folder. No number may be missing.
2. Open the 7-Zip File Manager, select the `.001` file and choose **Combine files** from the **File** menu. The name of the result has no `.001`. If the original extension is missing, add it yourself.
3. Check the result. Type the line below in a command prompt. The result must be exactly the same as the line `md5:` in the manifest.

```
certutil -hashfile JOINED_FILE MD5
```

> **Do not extract the `.001` file.** If the original is a ZIP, an ISO, a virtual disk or something similar, 7-Zip may extract what is inside it instead of joining the pieces.

> **Always check the joined file.** 7-Zip does not check whether the pieces are damaged. It joins damaged pieces just the same.

Without 7-Zip, or if the MD5 is different, you can also join the pieces with a command that is part of Windows. Type every piece in the order of the numbers, then check again:

```
copy /b NAME.001+NAME.002+NAME.003 JOINED_FILE
```

If it is still different, a piece is damaged. **Only check whether the pieces are intact** on the **Restore** page tells you which one.

### Replace only the pieces that changed

1. Run **Sync** first to get a new manifest.
2. On the **Split** page, choose the new manifest, press **Compare with an older manifest…**, choose the old one, and press **Only the changed pieces**.
3. Use the same name as before. Upload the new pieces and replace the old ones.
4. Create the recovery kit again.

> When you sync in step 1, **Piece size** must be the same as last time, or the two manifests cannot be compared. If you do not remember the setting, open the old manifest and look at `part_size`. It is in bytes; divide it by 1,073,741,824 to get GiB.

> If you changed the password of an encrypted container, delete the old pieces from the cloud. Anyone who knows the old password could still use them to open the container.

### RAR passwords

- **Do not use the password of the file itself.** A RAR password can be guessed faster, so using the same one would weaken the protection of the file too.
- The password is never saved, and it is gone when the program closes. **If you forget it, the pieces cannot be opened.** Keep it somewhere safe.
- Only plain Latin letters, digits and symbols are allowed. No spaces and no double quotation marks.

## All copies are damaged, but the cloud has pieces

1. **Check** tells you which pieces the damaged blocks belong to.
2. Download only those pieces.
3. Open **Repair** and add the downloaded files, or their folder, as a source. For RAR, enter the password. Press **Start repair**.
4. If something is still missing, the program lists the pieces it needs. Download them, add them and continue.

## Only the pieces are left

1. Prepare a drive with room for the whole file.
2. Open **Restore** and choose the manifest. Every recovery kit contains it.
3. Choose the folder with the pieces as the source, choose where to put the new file, and press **Start restore**.
4. At the end the program reads the whole file again. It is finished only when it says "Restore finished".

### Restore in batches

If the drive cannot hold all the pieces at once:

1. Download pieces 1 to 50 and press **Start restore**.
2. After writing, the program reads this batch back from the drive.
3. Read the result. Delete pieces only when it says "Written and confirmed by reading back. You can delete these pieces", and only the ones it lists.
4. Download the next batch and continue. The program remembers how far it got.

Please note:

- **If it does not say that you can delete them, keep them.** This also applies after a cancel or a crash, and when it says that the batch has not been confirmed.
- Only numbers that are certain are listed. Keep everything else. Every file that is listed was read from start to end this time and matches the manifest completely.
- If there are two or more files with the same number, such as `a.001` and `b.001`, the program cannot promise that each one is good. It never lists them as deletable. Keep all of them for now. To tell them apart, use **Only check whether the pieces are intact**.
- If it says that the data written to the drive is wrong, keep the pieces and run it again. If this keeps happening, the drive may be unreliable.

Until the restore is finished there are two more files next to the output, `.partial` and `.progress.json`. Do not delete or rename them. If only the `.partial` is left, the program cannot be sure that it made it, and asks before taking it over. If it is a file of your own, choose **Back**.

## You have RAR pieces but no WinRAR

There are two ways:

1. Install WinRAR 7.23 or later and run it again.
2. Extract every RAR with 7-Zip, using the password. You get files such as `data.001` and `data.002`. Put them all in one folder and use that folder as the source.

The second way cannot use the recovery records, so a damaged RAR may fail to extract.

## A piece from the cloud is damaged

Do not throw a damaged RAR away yet:

1. With WinRAR installed, the program first repairs it with its recovery record.
2. If that is not enough, it still uses the parts that are intact and lists only what is really missing.
3. Only then do you need to download that piece again.

The program never changes the files you downloaded.

**How to tell whether the files in the cloud are still good**: download a few now and then and choose **Only check whether the pieces are intact** on the **Restore** page. Or compare the MD5 shown by your cloud service with the `.md5` file in the `manifests` folder. Pieces with a wrong password, a wrong length or a read error are listed as bad or as not checked, never as intact.

## Recovery kit

Press **Create recovery kit** on the **Recovery kit** page. Every copy gets a `CopyMend_Recovery_Kit` folder next to it, with the program (the same `CopyMend_V1.0_win64.zip` as the download), its source code, the manifests, `RESTORE_GUIDE.txt` for people who have never seen the program, and `recover.py`, which works without it. Do this again after every sync or split. Older manifests are kept.

## Update a copy at another place and send only the differences

One copy is somewhere else. There is a computer there, and it can reach your network, for example through a VPN. You do not have to carry a drive back and forth or send the whole file again.

This is another way to use **Repair**: the manifest is the new one, the file to repair is the old copy at the other place, and the source is your up-to-date file. Below, "home" is the place with the up-to-date file.

> This has been confirmed with local files, but not yet over a real network share. Try it with a small file first.

1. At home: after changing the file, close or unmount it. Open **Sync**, choose only a source, leave the targets empty, and press **Create manifest**.
2. At home: share the folder that holds the file with Windows file sharing (SMB). Make the share **read-only**.
3. At the other place: set up CopyMend and copy the new manifest into its `manifests` folder. It is small, about 1 MB for a 500 GB file.
4. At the other place: map the shared folder to a drive letter, for example `Z:`.
5. At the other place: open **Repair** and choose the new manifest. **File to repair** is the **old copy at that place**. **Source** is the up-to-date file on `Z:`.
6. The program may ask whether this is another version. Here you do want to change the version, so make sure that you chose the right file and manifest, then continue.
7. "Repair finished" means that the copy now matches the new manifest completely.

**Why only the differences are sent**: the program first reads the copy on the drive next to it and compares it with the manifest to find the blocks that differ. Only those blocks are read over the network, and each one is checked before it is written. The smallest unit is 32 MB, so changing a single byte still sends 32 MB. The full check at the end reads only the drive at that place too.

Please note:

- **Use Repair, not Sync.** Sync would read the whole source over the network.
- **Run the program where the file to be changed is.** If you run it at home instead, the whole remote file is read over the network twice.
- **Create the manifest after the last change**, and do not use the file at home during the repair. With an outdated manifest, content that does not match is not written, but the repair cannot finish either.
- **It works in one direction only.** Always treat the same side as the original. If both sides were changed, the changes at the other place are overwritten.
- **The connection must be stable, with at least about 2 Mbps.** What counts is the upload speed at home. If reading one block takes longer than 3 minutes, the program assumes that the drive has stopped responding, and stops.
- **Do not use the copy at the other place until you see "Repair finished".** After a lost connection or a cancel, it holds a mix of old and new content. The file at home is not affected. When the connection is back, run the same steps again.
- Use it only on your own network or through a VPN. Do not open file sharing to the internet.
- The first time, you still have to bring the whole file there. After that, only the differences are needed.

**If you cannot reach your network from there**: take the changed parts with you. Follow "Replace only the pieces that changed", compare with the manifest of the version that is at the other place now, and make only the changed pieces. Take the new manifest and these pieces along, and use the folder with the pieces as the source in **Repair**. Both manifests must have the same file size and the same **Piece size**, or they cannot be compared. You set **Piece size** on the **Sync** page when you create the manifest. The smaller it is, the less you have to carry.

## Move to another computer

Close the program and copy the whole program folder: the exe, `_internal`, `manifests` and everything else in it. The exe alone does not work.

If you only have a recovery kit, extract the whole of `CopyMend_V1.0_win64.zip` from it and run the exe in the extracted folder. The manifest is in the kit too; pick it with **Choose manifest…**.

To find out whether the program works on the other computer, open a command prompt in the program folder and run the line below. It tries every function on small fake files in that folder, without showing a window, and writes `selftest_result.txt`. Without WinRAR, the RAR steps are marked SKIPPED, which means they were not tested.

```
CopyMend_V1.0.exe --selftest AN_EMPTY_FOLDER
```

---

## Questions

**Can I sync while the file is in use?** No. Close or unmount it first, or its content keeps changing.

**I unplugged a drive or the power went out.** Run the same job again. It continues or starts over by itself and checks the result as always.

**A drive does not respond.** After 3 minutes the program skips that drive and carries on with the others.

**"Access was denied (read-only, or no permission)."** Most often, the target file is set to read-only. Right-click the file, choose Properties, clear **Read-only**, and run the job again. Set it back afterwards. The source is only read, so it can stay read-only.

**The drive is fine, but the check says that some blocks differ.** Most often, that copy was mounted with write access. See [Mounting can change the file](#mounting-can-change-the-file).

**"The differences exceed the limit."** This protects you from choosing the wrong file. If the file is right, raise the difference limit and run it again. When writing, differences found before the limit was reached may already have been overwritten.

**What is `CopyMend_repair_tmp`?** A temporary folder used while repairing a damaged RAR. It is deleted automatically. If a power cut left it behind, you can delete it.

**"There is an unknown .partial file" while splitting.** An unfinished piece is called `.partial`. If the output folder holds one that this program did not leave there, it asks first and does not delete it on its own.

**"There may be an unfinished file (.partial)" while splitting.** The drive did not respond for so long that the program could not clean up. That file is incomplete, so do not upload it. Once the drive works again, run the same range again.

**The program says it does not understand the content of a `.md5` file.** The output folder or the `manifests` folder already has a `.md5` with this name in another format. Move it away or choose another name.

**"This manifest was made by a newer version of CopyMend."** Download the newer version. This version does not use the manifest, so that it cannot misread it.

**Will the computer go to sleep?** Not while a job is running. Plug in a laptop and keep the lid open.
