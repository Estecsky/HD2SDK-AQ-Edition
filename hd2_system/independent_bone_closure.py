"""Independent Unit Rest dependencies, separate from skin/physics ownership.

All body pieces use the same authored public animation skeleton, including
unweighted IK/twist/grip landmarks. Custom bones still belong only to their
actual mesh, light or physics consumers; empty vertex groups are not consumers.
"""

from .independent_packaging import BODY_PART_SLOTS
from .unit_rig_profiles import load_avatar_source


def independent_export_bones(bones, used_bone_names, part_slot, *, template=None, name_hash=None):
    """Return authored bones plus ancestors, in the original armature order.

    This is called only for disposable independent-save meshes. Do not add
    vertex groups, fake weights, or physical consumers to keep Rest dependencies.
    A helmet can also contain public bones under a moved collider parent.
    Refresh these existing branches without adding an unused body skeleton.
    """
    bones = list(bones)
    by_name = {bone.name: bone for bone in bones}
    required = set(used_bone_names)
    children = {}
    if part_slot in BODY_PART_SLOTS:
        # The profile builder maps these exact public names. Include fingers as
        # well: hand-grip fitting can consume their unweighted Rest landmarks.
        required.update(bone['name'] for bone in load_avatar_source()
                        if bone['name'] in by_name)
    elif part_slot == 'Head' and template is not None:
        # Some helmets already have a full native rig. If an authored elbow
        # replaces its native Rest, leaving its unweighted native wrist intact
        # would mix two incompatible local and world frames in the same Unit.
        slots = {value: i for i, value in enumerate(template.NameHashes)}
        for source in load_avatar_source():
            name = source['name']
            index = slots.get(name_hash(name))
            if index is not None and name in by_name:
                parent = template.TransformEntries[index].ParentBone
                children.setdefault(parent, []).append(name)

    closure = set()
    pending = list(required)
    while pending:
        bone = by_name.get(pending.pop())
        if bone is None or bone.name in closure:
            continue
        closure.add(bone.name)
        if bone.parent is not None:
            pending.append(bone.parent.name)
        if children:
            index = slots.get(name_hash(bone.name))
            if index in children:
                original = template.TransformMatrices[index].v
                authored = bone.matrix
                if any(abs(authored[r][c] - original[4*c + r]) > 1e-6
                       for r in range(3) for c in range(4)):
                    pending.extend(children[index])
    return [bone for bone in bones if bone.name in closure]
