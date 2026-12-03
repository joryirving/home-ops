# LaneProfile bootstrap handover

The first stage disables pruning for the `courier-config` Flux Kustomization.
Flux still applies the existing LaneProfiles. The Courier bootstrap configuration
stays empty, so the operator does not write their specs.

Do not remove the LaneProfile manifests or add bootstrap ownership labels in this
stage. Wait for the first stage to reconcile before preparing the transfer.

## Before the transfer

1. Confirm that `courier-config` is Ready and has `spec.prune: false` in the
   main cluster. Confirm that its inventory still contains all four profiles.
2. Record the UID, spec, annotations, status, and active run references for
   `frontier`, `local`, `minimax`, and `rebase` in namespace `llm`. Preserve
   both suspended profiles and all cooldowns.
3. Render the pinned Courier chart with all four complete profile specs under
   `laneProfiles`. Compare each resulting bootstrap spec with the current
   LaneProfile spec. Resolve every difference before proceeding.
4. Obtain operator approval for the handover and rollback plan.

## Transfer plan

The transfer requires separate changes and verification between stages. Do not
combine them in one commit or rely on reconciliation order within a commit.

1. Stop Flux from writing the profile specs by removing them from its source
   only after pruning is disabled. Verify that Flux has reconciled the new
   inventory and that all four objects retain their UIDs, specs, annotations,
   status, and run references. The transfer must also account for any remaining
   resources in the `courier-config` inventory before retiring it.
2. With explicit operator approval, label the existing profiles
   `courier.misospace.dev/bootstrap-managed=true`. Verify the labels and the
   recorded state. The pinned Courier reconciler refuses unmanaged collisions;
   it does not adopt profiles on its own.
3. Enable the verified chart `laneProfiles` values in a later change. Verify
   that the operator accepts all profiles and that their specs match the
   recorded desired specs. Check UIDs, suspension annotations, cooldowns,
   status, and active run references again. There must be only one spec writer.
4. Retire redundant configuration and update the coding-loop documentation
   after the transfer is verified. Never delete the existing profiles.

## Rollback

Before the ownership labels are added, restore the original Flux manifests with
pruning still disabled. After the labels are added, first disable the operator's
bootstrap configuration and verify that it no longer writes the specs. Then
remove the ownership labels with operator approval, restore the original Flux
manifests, and verify the same object identities and state. Keep pruning disabled
until the inventory and ownership are verified. Do not delete and recreate a
profile to resolve a collision.
