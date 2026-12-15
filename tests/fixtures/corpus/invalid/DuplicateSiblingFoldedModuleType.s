"Syntax version 2.23, date: 2026-12-15-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-12-15-12:00:00.000, name: DuplicateSiblingFoldedModuleType"
(* INVALID: two module-type instances in one container share a label and their module-type names fold to one key. Expected: SL-V004. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   ChildType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Value: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*ChildType*);

SUBMODULES
   Shared Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : ChildType;
   Shared Invocation ( 0.5 , 0.1 , 0.0 , 0.3 , 0.3 ) : childtype;


ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
