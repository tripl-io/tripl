---
title: Invite your team
sidebar_position: 9
description: Invite people into the organization, then give them access to a project as editors or viewers.
---

# Invite your team

**You will:** bring a teammate in and decide what they can see and change.

**You need:** to be an **owner** or **admin** of the organization.

Access has two layers, and it helps to know them before you start:

- **The organization role** (*owner*, *admin* or *member*) says who runs the
  place. Owners and admins see every project and manage people and data sources.
  Most people are *members*. (API keys are personal: everyone creates and revokes
  their own.)
- **The project role** (*editor* or *viewer*) says what a member may do in one
  project. Editors change the plan and the alerts; viewers read.

## 1. Send an invitation

Open the settings, then **Invitations** in the **Organization** group. Enter the
person's email, keep the role at **Member** unless they will run the
organization, and press **Create invite link**.

Three optional fields save the second step and the explaining:

- **Project**: the project they will work in. Accepting the invitation adds
  them to it and opens its Home, so they never land on an empty screen.
- **Project role**: **Viewer** or **Editor** in that project. You can grant
  only a role you could give them under **Project settings → Access** yourself.
  It never lowers the organization's default access to projects.
- **Note**: a few words from you (up to 500 characters), such as which events
  are theirs. It is shown as plain text, marked as your note, on the invitation
  page and in the invitation email.

If the project is deleted before they accept, or you can no longer manage its
members, the invitation still brings them into the organization, without the
project. The list of pending invitations shows the project and role each one
carries.

![Settings → Invitations: email address, organization role, the project they start in, their role there and a note](/img/screenshots/invitations.light.webp#gh-light-mode-only)
![Settings → Invitations: email address, organization role, the project they start in, their role there and a note](/img/screenshots/invitations.dark.webp#gh-dark-mode-only)

**Copy the link** it shows you. It appears only once, so send it straight away
over chat or email. Under the link is a **message to send with it**: two
sentences on what tripl is and that there is nothing for them to set up, then
the link. **Copy message** and paste it in your own chat, so the link does not
arrive unexplained. When the instance has email set up, tripl also mails the
address the same explanation, under your name. They open the link, which names
you and the organization, choose a password, and they are in.

Point them to [You were added to a project](../use/you-were-added.md): what
tripl is for them, what will arrive, and what is expected of them.

On a **public demo**, tripl only creates the link and sends no email. Invitations
always grant **Member**. The colleague signs in with Google using the invited
address, then returns to the link and accepts it. They keep their own workspace
and gain **Viewer** access to the inviting organization's demo projects: the
ones ready when they accept, and every demo generated there afterwards. See [Public demo limits](../run/public-demo.md#share-a-demo-with-colleagues).

## 2. Give them a project

A new member normally sees no projects yet; a public-demo invite grants the
organization's demo projects as described above. Open the project, then **Project settings →
Access**, and add them as an **Editor** or a **Viewer**.

![Project settings → Access: who can see this project, and in which role](/img/screenshots/project-access.light.webp#gh-light-mode-only)
![Project settings → Access: who can see this project, and in which role](/img/screenshots/project-access.dark.webp#gh-dark-mode-only)

When you add someone, you can also tick the event types they will work on
under **Subscribe to**: they are subscribed to each, as if they had pressed
**Watch**, so its signals reach their notification bell. They get a **You were
added to *project* as *role*** notice in the bell, and by email unless they
turned mention emails off. A *No access* row sends nothing and subscribes them
to nothing.

The same page changes someone's role later, or removes them from the project.

:::tip Everyone sees everything?
If every member should see every project, set the organization's **default
access to projects** to *viewer* or *editor* under **Organization → Details**.
A row on a project's **Access** page still overrides it for that project, and
*No access* there keeps someone out.
:::

## Next

Signing in with your company's identity provider, groups and automatic
provisioning are covered in the [Administration guide](../administer/admin-guide.md),
along with what each role may do in detail.
