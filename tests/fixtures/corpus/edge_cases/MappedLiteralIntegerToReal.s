"Syntax version 2.23, date: 2026-12-15-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-12-15-12:00:00.000, name: MappedLiteralIntegerToReal"
(* EDGE: a Real formal accepts an Integer literal with value conversion. Expected: no findings. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   ChildType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Gain: real := 0.0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*ChildType*);

SUBMODULES
   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.8 , 0.8 ) : ChildType (
      Gain => 3);


ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
