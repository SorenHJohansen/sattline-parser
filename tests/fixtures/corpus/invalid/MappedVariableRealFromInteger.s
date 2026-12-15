"Syntax version 2.23, date: 2026-12-15-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-12-15-12:00:00.000, name: MappedVariableRealFromInteger"
(* INVALID: a Real formal mapped from an Integer variable would share storage with different types. Expected: SL-V027. *)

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

LOCALVARIABLES
   Counter: integer := 0;

SUBMODULES
   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.8 , 0.8 ) : ChildType (
      Gain => Counter);


ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
